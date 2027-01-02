        window.allThemesCatalog = [];
        window.activeThemeObj = null;

        function hexToRgbStr(hex) {
            const h = (hex || '#10b981').replace('#', '');
            if (h.length !== 6) return '16, 185, 129';
            const r = parseInt(h.slice(0, 2), 16) || 16;
            const g = parseInt(h.slice(2, 4), 16) || 185;
            const b = parseInt(h.slice(4, 6), 16) || 129;
            return `${r}, ${g}, ${b}`;
        }

        function applyThemeVariables(themeObj, mode) {
            if (!themeObj) return;
            window.activeThemeObj = themeObj;
            const root = document.documentElement;
            const activeMode = mode || root.getAttribute('data-theme') || 'dark';
            root.setAttribute('data-palette', themeObj.id || 'emerald');
            root.style.setProperty('--theme-primary', themeObj.primary || '#10b981');
            root.style.setProperty('--theme-primary-rgb', themeObj.primary_rgb || hexToRgbStr(themeObj.primary));
            root.style.setProperty('--theme-primary-hover', themeObj.primary_hover || themeObj.primary || '#059669');
            root.style.setProperty('--theme-secondary', themeObj.secondary || '#6366f1');
            root.style.setProperty('--theme-secondary-rgb', themeObj.secondary_rgb || hexToRgbStr(themeObj.secondary));

            if (activeMode === 'dark') {
                root.style.setProperty('--memoria-bg', themeObj.dark_bg || '#0c0f17');
                root.style.setProperty('--memoria-inner-bg', themeObj.dark_surface || themeObj.dark_bg || '#10141d');
                root.style.setProperty('--memoria-card-bg', themeObj.dark_card || '#161b26');
                root.style.setProperty('--memoria-glass-bg', themeObj.dark_card || 'rgba(22, 27, 38, 0.88)');
            } else {
                root.style.setProperty('--memoria-bg', themeObj.light_bg || '#f4f7fb');
                root.style.setProperty('--memoria-inner-bg', themeObj.light_surface || '#f8fafc');
                root.style.setProperty('--memoria-card-bg', themeObj.light_card || '#ffffff');
                root.style.setProperty('--memoria-glass-bg', 'rgba(255, 255, 255, 0.94)');
            }
        }

        function toggleThemeMenu() {
            const menu = document.getElementById('theme-popover-menu');
            if (menu) menu.classList.toggle('hidden');
        }

        async function loadThemes() {
            try {
                const res = await fetch('/api/themes');
                if (!res.ok) return;
                const data = await res.json();
                window.allThemesCatalog = data.themes || [];
                const savedPalette = localStorage.getItem('memoria_palette') || data.active_palette || 'emerald';
                const savedMode = localStorage.getItem('gaskb_theme') || data.active_mode || 'dark';
                const currentTheme = window.allThemesCatalog.find(t => t.id === savedPalette) || data.theme;
                applyThemeVariables(currentTheme, savedMode);
                renderThemeMenu(savedPalette);
            } catch (e) {
                console.warn('Error loading themes:', e);
            }
        }

        function renderThemeMenu(activeId) {
            const list = document.getElementById('theme-presets-list');
            if (!list) return;
            list.innerHTML = '';
            const safeHex = (val) => (/^#[0-9a-fA-F]{6}$/.test(String(val || '')) ? val : '#10b981');
            window.allThemesCatalog.forEach(t => {
                const isSelected = t.id === activeId;
                const row = document.createElement('div');
                row.className = `flex items-center justify-between px-2.5 py-1.5 rounded-xl cursor-pointer transition ${isSelected ? 'bg-emerald-500/20 border border-emerald-500/40 text-white font-semibold' : 'hover:bg-[#10141d] text-slate-300'}`;

                const selectWrap = document.createElement('div');
                selectWrap.className = 'flex items-center gap-2 flex-1';
                selectWrap.addEventListener('click', () => selectThemePalette(t.id));

                const dot = document.createElement('span');
                dot.className = 'w-3 h-3 rounded-full inline-block border border-white/20 shrink-0 shadow-sm';
                dot.style.backgroundColor = safeHex(t.primary);

                const nameEl = document.createElement('span');
                nameEl.className = 'text-xs';
                nameEl.textContent = String(t.name || t.id || 'Theme');

                selectWrap.appendChild(dot);
                selectWrap.appendChild(nameEl);
                row.appendChild(selectWrap);

                if (!t.builtin) {
                    const delBtn = document.createElement('button');
                    delBtn.type = 'button';
                    delBtn.className = 'text-slate-500 hover:text-rose-400 p-0.5';
                    delBtn.title = 'Delete custom theme';
                    delBtn.innerHTML = svgIcon('x', 'w-3 h-3');
                    delBtn.addEventListener('click', (ev) => {
                        ev.stopPropagation();
                        deleteCustomTheme(t.id);
                    });
                    row.appendChild(delBtn);
                }

                list.appendChild(row);
            });
        }

        async function selectThemePalette(paletteId) {
            localStorage.setItem('memoria_palette', paletteId);
            const t = window.allThemesCatalog.find(x => x.id === paletteId);
            const mode = document.documentElement.getAttribute('data-theme') || 'dark';
            if (t) applyThemeVariables(t, mode);
            renderThemeMenu(paletteId);
            try {
                await fetch('/api/themes/active', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ palette: paletteId, mode })
                });
            } catch (e) {
                console.warn(e);
            }
        }

        function openCustomThemeModal() {
            document.getElementById('theme-popover-menu')?.classList.add('hidden');
            document.getElementById('custom-theme-modal')?.classList.remove('hidden');
        }

        function previewCustomTheme() {
            const primary = document.getElementById('custom-theme-primary')?.value || '#06b6d4';
            const secondary = document.getElementById('custom-theme-secondary')?.value || '#3b82f6';
            const dark_bg = document.getElementById('custom-theme-bg')?.value || '#09111e';
            const dark_card = document.getElementById('custom-theme-card')?.value || '#122036';
            applyThemeVariables({
                id: 'preview',
                primary,
                primary_rgb: hexToRgbStr(primary),
                secondary,
                secondary_rgb: hexToRgbStr(secondary),
                dark_bg,
                dark_surface: dark_bg,
                dark_card,
                light_bg: '#f8fafc',
                light_card: '#ffffff'
            });
        }

        async function saveCustomTheme(e) {
            e.preventDefault();
            const name = document.getElementById('custom-theme-name')?.value || 'Custom Theme';
            const primary = document.getElementById('custom-theme-primary')?.value || '#06b6d4';
            const secondary = document.getElementById('custom-theme-secondary')?.value || '#3b82f6';
            const dark_bg = document.getElementById('custom-theme-bg')?.value || '#09111e';
            const dark_card = document.getElementById('custom-theme-card')?.value || '#122036';
            try {
                const res = await fetch('/api/themes', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name, primary, secondary, dark_bg, dark_card })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Error saving theme'));
                    return;
                }
                const data = await res.json();
                localStorage.setItem('memoria_palette', data.active_palette);
                closeModal('custom-theme-modal');
                await loadThemes();
            } catch (err) {
                alert('Error saving theme: ' + err);
            }
        }

        async function deleteCustomTheme(themeId) {
            try {
                await fetch(`/api/themes/${themeId}`, { method: 'DELETE' });
                localStorage.setItem('memoria_palette', 'emerald');
                await loadThemes();
            } catch (e) {
                console.warn(e);
            }
        }

        function exportCustomThemeJson() {
            const payload = {
                name: document.getElementById('custom-theme-name')?.value || 'Custom Theme',
                primary: document.getElementById('custom-theme-primary')?.value || '#06b6d4',
                secondary: document.getElementById('custom-theme-secondary')?.value || '#3b82f6',
                dark_bg: document.getElementById('custom-theme-bg')?.value || '#09111e',
                dark_card: document.getElementById('custom-theme-card')?.value || '#122036'
            };
            copyToClipboard(JSON.stringify(payload, null, 2), 'Custom Theme JSON copied to clipboard!');
        }

        function importCustomThemeJson() {
            const raw = prompt('Paste Custom Theme JSON:');
            if (!raw) return;
            try {
                const obj = JSON.parse(raw);
                if (obj.name) document.getElementById('custom-theme-name').value = obj.name;
                if (obj.primary) document.getElementById('custom-theme-primary').value = obj.primary;
                if (obj.secondary) document.getElementById('custom-theme-secondary').value = obj.secondary;
                if (obj.dark_bg) document.getElementById('custom-theme-bg').value = obj.dark_bg;
                if (obj.dark_card) document.getElementById('custom-theme-card').value = obj.dark_card;
                previewCustomTheme();
            } catch (e) {
                alert('Invalid JSON: ' + e);
            }
        }

        // --- Security & Authentication (Issue #15) ---
        async function loadSecuritySettings() {
            try {
                const res = await fetch('/api/security/status');
                if (!res.ok) { document.getElementById("security-bootstrap-notice")?.classList.remove("hidden"); return; }
                document.getElementById("security-bootstrap-notice")?.classList.add("hidden");
                const data = await res.json();
                const reqToggle = document.getElementById('sec-require-token-toggle');
                const tokInput = document.getElementById('sec-api-token-input');
                const badge = document.getElementById('sec-status-badge');
                const logoutBtn = document.getElementById('btn-logout-sidebar');
                if (logoutBtn) logoutBtn.classList.toggle('hidden', !data.web_password_enabled);
                if (reqToggle) reqToggle.checked = !!data.api_token_required;
                if (tokInput) { tokInput.value = data.api_token_masked || ''; tokInput.dataset.secret = 'false'; }
                const legacy = document.getElementById('sec-legacy-token-toggle');
                if (legacy) legacy.checked = !!data.legacy_token_enabled;
                if (badge) {
                    if (data.api_token_required || data.web_password_enabled) {
                        badge.className = 'text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30 font-mono';
                        badge.innerText = `Web: ${data.web_password_enabled ? 'Protected' : 'Legacy LAN'} · Agent: ${data.api_token_required ? 'Protected' : 'Open LAN'}`;
                    } else {
                        badge.className = 'text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700 font-mono';
                        badge.innerText = 'Open LAN Mode';
                    }
                }
                await loadMcpOnboardingConfig();
                await loadAgentCredentials();
            } catch (e) {
                console.warn('Error loading security settings:', e);
            }
        }

        async function logoutSession() {
            try {
                await fetch('/api/auth/logout', { method: 'POST' });
            } catch (_) {
                // ignore network error and redirect to login
            }
            window.location.href = '/login';
        }

        async function saveSecuritySettings() {
            const api_token_required = document.getElementById('sec-require-token-toggle')?.checked || false;
            const web_password = document.getElementById('sec-web-password-input')?.value || '';
            try {
                const response = await fetch('/api/security/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ api_token_required, web_password, legacy_token_enabled: document.getElementById('sec-legacy-token-toggle')?.checked || false })
                });
                if (!response.ok) throw new Error(await extractApiError(response, 'Access denied or invalid settings'));
                const pwField = document.getElementById('sec-web-password-input');
                if (pwField) pwField.value = '';
                await loadSecuritySettings();
                alert('Security settings updated!');
            } catch (e) {
                alert('Error saving security settings: ' + e.message);
            }
        }

        async function regenerateApiToken() {
            try {
                const res = await fetch('/api/security/token/generate', { method: 'POST' });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Unable to regenerate token'));
                    return;
                }
                const data = await res.json();
                await loadSecuritySettings();
                const tokenInput = document.getElementById('sec-api-token-input');
                tokenInput.value = data.api_token;
                tokenInput.dataset.secret = 'true';
            } catch (e) {
                alert('Error regenerating token: ' + e);
            }
        }

        function copyApiToken() {
            const input = document.getElementById('sec-api-token-input');
            const tok = input?.dataset.secret === 'true' ? input.value : '';
            if (tok) {
                copyToClipboard(tok, 'Bearer Token copied to clipboard!');
            }
        }

        async function loadBackupsList() {
            const list = document.getElementById('admin-backups-list');
            if (!list) return;
            try {
                const res = await fetch('/api/admin/backups', { cache: 'no-store' });
                if (!res.ok) return;
                const data = await res.json();
                const items = data.backups || [];
                list.replaceChildren();
                if (!items.length) {
                    const p = document.createElement('p');
                    p.className = 'text-slate-500';
                    p.textContent = tr('backup_none', 'No backups created yet.');
                    list.appendChild(p);
                    return;
                }
                items.forEach((b) => {
                    const row = document.createElement('div');
                    row.className = 'flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-xl bg-[#10141d] border border-cardborder';
                    const name = document.createElement('span');
                    name.className = 'font-mono text-emerald-300';
                    name.textContent = b.filename || b.path || 'backup.db';
                    const meta = document.createElement('span');
                    meta.className = 'text-[11px] text-slate-400 font-mono';
                    const sizeKb = ((b.size_bytes || 0) / 1024).toFixed(1);
                    meta.textContent = `${sizeKb} KB · ${(b.created_at || b.modified_at || '').slice(0, 19).replace('T', ' ')}`;
                    row.append(name, meta);
                    list.appendChild(row);
                });
            } catch (e) {
                console.warn('Error loading backups:', e);
            }
        }

        async function createAdminBackup() {
            const btn = document.getElementById('btn-create-backup');
            if (btn) btn.disabled = true;
            try {
                const res = await fetch('/api/admin/backup', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ keep: 7 })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Backup failed'));
                    return;
                }
                const data = await res.json();
                await loadBackupsList();
                alert(`Backup created: ${data.filename || data.path} (${data.duration_ms ?? 0} ms)`);
            } catch (e) {
                alert('Error creating backup: ' + e);
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        async function loadAgentCredentials() {
            const response = await fetch('/api/security/credentials', {cache: 'no-store'});
            if (!response.ok) return;
            const data = await response.json();
            const list = document.getElementById('credential-list');
            list.replaceChildren();
            for (const credential of data.credentials) {
                const row = document.createElement('div');
                row.className = 'flex flex-wrap justify-between gap-2 border border-cardborder rounded-lg p-2 text-xs';
                const label = document.createElement('span');
                label.textContent = credential.name + ' · ' + credential.scopes.join(', ') + (credential.revoked_at ? ' · ' + tr('credential_revoked', 'Revoked') : '');
                row.append(label);
                if (!credential.revoked_at) {
                    const button = document.createElement('button');
                    button.type = 'button';
                    button.className = 'text-rose-400 underline';
                    button.textContent = tr('credential_revoke', 'Revoke');
                    button.onclick = async () => {
                        const result = await fetch('/api/security/credentials/' + encodeURIComponent(credential.id), {method: 'DELETE'});
                        if (result.ok) await loadAgentCredentials();
                        else document.getElementById('credential-error').textContent = tr('credential_failed', 'Credential operation failed');
                    };
                    row.append(button);
                }
                list.append(row);
            }
        }

        async function createAgentCredential() {
            const error = document.getElementById('credential-error');
            error.textContent = '';
            document.getElementById('credential-token').value = '';
            document.getElementById('credential-secret').hidden = true;
            const name = document.getElementById('credential-name').value.trim();
            const scopes = Array.from(document.querySelectorAll('input[name="credential-scope"]:checked'), input => input.value);
            try {
                const response = await fetch('/api/security/credentials', {
                    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name, scopes})
                });
                if (!response.ok) throw new Error('Credential creation failed');
                const credential = await response.json();
                document.getElementById('credential-token').value = credential.token;
                document.getElementById('credential-secret').hidden = false;
                document.getElementById('credential-name').value = '';
                await loadAgentCredentials();
            } catch (e) {
                error.textContent = tr('credential_failed', 'Credential operation failed');
            }
        }

        // --- First-Run Onboarding & MCP Configurator (Issue #17) ---
        function toggleOnboardingBanner(show) {
            const el = document.getElementById('onboarding-wizard-banner');
            if (!el) return;
            if (show === true) el.classList.remove('hidden');
            else if (show === false) el.classList.add('hidden');
            else el.classList.toggle('hidden');
        }

        async function loadMcpOnboardingConfig() {
            try {
                const res = await fetch('/api/onboarding/mcp-config');
                if (!res.ok) return;
                const data = await res.json();
                const pre = document.getElementById('onboarding-mcp-snippet');
                if (pre && data.config) {
                    pre.innerText = JSON.stringify(data.config, null, 2);
                }
            } catch (e) {
                console.warn(e);
            }
        }

        function copyMcpConfigSnippet() {
            const pre = document.getElementById('onboarding-mcp-snippet');
            if (pre) {
                copyToClipboard(pre.innerText, 'MCP Configuration JSON copied to clipboard!');
            }
        }

        async function loadDemoDatasetFromWizard() {
            const btn = document.getElementById('btn-onboarding-demo');
            if (btn) {
                btn.disabled = true;
                btn.innerText = '⏳ Seeding Demo Dataset...';
            }
            try {
                const res = await fetch('/api/seed', { method: 'POST' });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Error loading demo dataset'));
                    return;
                }
                const data = await res.json();
                await fetchStats();
                alert(`Loaded Demo Dataset (${data.seeded_conversations || 6} conversations, verified Facts & Decisions)!`);
            } catch (e) {
                alert('Error loading demo dataset: ' + e);
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = tr('onboarding_load_demo_btn', 'Load Demo Dataset (6 Chats + Facts/Decisions)');
                }
            }
        }

        // --- PWA & Web Share Target Integration (Issue #27 / v2.4.0) ---
        let pendingSharedData = null;

        function registerServiceWorker() {
            if ('serviceWorker' in navigator) {
                window.addEventListener('load', () => {
                    navigator.serviceWorker.register('/service-worker.js', { scope: '/' })
                        .then((reg) => {
                            console.log('[EngramVault PWA] Service Worker registered with scope:', reg.scope);
                        })
                        .catch((err) => {
                            console.warn('[EngramVault PWA] Service Worker registration failed:', err);
                        });
                });
            }
        }

        function checkWebShareTarget() {
            const params = new URLSearchParams(window.location.search);
            const isShare = params.get('share') === 'true' || params.has('text') || params.has('url') || params.has('title');
            if (isShare) {
                const title = (params.get('title') || '').trim();
                const text = (params.get('text') || '').trim();
                const url = (params.get('url') || '').trim();
                const fullText = [title, text, url].filter(Boolean).join(' - ').trim();

                if (fullText) {
                    pendingSharedData = { title, text, url, fullText };
                    const banner = document.getElementById('share-target-banner');
                    const preview = document.getElementById('share-target-preview');
                    const queryInput = document.getElementById('query-input');

                    if (preview) preview.textContent = fullText;
                    if (queryInput) queryInput.value = fullText;
                    if (banner) banner.classList.remove('hidden');

                    switchTab('ask');

                    // Clean URL query parameters without reloading
                    try {
                        window.history.replaceState({}, document.title, window.location.pathname);
                    } catch (e) {
                        // ignore
                    }
                }
            }
        }

        function dismissShareBanner() {
            const banner = document.getElementById('share-target-banner');
            if (banner) banner.classList.add('hidden');
        }

        function saveShareAsFact() {
            if (!pendingSharedData) return;
            openNewStatementModal();
            const subjectInput = document.getElementById('new-stmt-subject');
            const objectInput = document.getElementById('new-stmt-object');
            
            if (subjectInput) subjectInput.value = pendingSharedData.title || 'Shared Mobile Note';
            if (objectInput) objectInput.value = pendingSharedData.url || pendingSharedData.text || pendingSharedData.fullText;
            dismissShareBanner();
        }

        function saveShareAsDecision() {
            if (!pendingSharedData) return;
            openNewDecisionModal();
            const topicInput = document.getElementById('new-dec-topic');
            const textInput = document.getElementById('new-dec-text');
            
            if (topicInput) topicInput.value = pendingSharedData.title || 'Mobile Decision';
            if (textInput) textInput.value = pendingSharedData.fullText;
            dismissShareBanner();
        }

        window.addEventListener('DOMContentLoaded', () => {
            const savedTheme = localStorage.getItem('gaskb_theme') || 'dark';
            document.documentElement.setAttribute('data-theme', savedTheme);
            if (savedTheme === 'dark') {
                document.documentElement.classList.add('dark');
                const icon = document.getElementById('theme-toggle-icon');
                if (icon) icon.innerHTML = '<use href="#icon-moon"></use>';
            } else {
                document.documentElement.classList.remove('dark');
                const icon = document.getElementById('theme-toggle-icon');
                if (icon) icon.innerHTML = '<use href="#icon-sun"></use>';
            }

            if (localStorage.getItem('gaskb_sidebar_collapsed') === '1') {
                const sidebar = document.getElementById('app-sidebar');
                const icon = document.getElementById('sidebar-collapse-icon');
                if (sidebar) sidebar.classList.add('collapsed');
                if (icon) icon.innerText = '⇥';
            }

            registerServiceWorker();
            checkWebShareTarget();
            initI18n();
            loadThemes();
            fetchStats();
            loadSettingsSummary();
            loadJevSettings();
            loadSecuritySettings();
        });
