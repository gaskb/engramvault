        window.i18nBundles = {};

        function tr(key, fallback) {
            const bundle = (window.i18nBundles && window.i18nBundles[window.currentLang]) || (window.i18nBundles && window.i18nBundles['en']);
            if (bundle && bundle.ui && bundle.ui[key]) {
                return bundle.ui[key];
            }
            return fallback;
        }

        async function initI18n() {
            try {
                const res = await fetch('/api/i18n');
                const data = await res.json();
                window.i18nBundles = data.locales || {};
                const savedLang = localStorage.getItem('memoria_lang') || data.default_lang || 'en';
                const sel = document.getElementById('lang-selector');
                if (sel) sel.value = savedLang;
                applyI18n(savedLang);
            } catch (e) {
                console.error('Error loading i18n:', e);
            }
        }

        function applyI18n(lang) {
            const bundle = (window.i18nBundles && window.i18nBundles[lang]) || (window.i18nBundles && window.i18nBundles['en']);
            if (!bundle || !bundle.ui) return;
            const ui = bundle.ui;
            document.querySelectorAll('[data-i18n]').forEach(el => {
                const key = el.getAttribute('data-i18n');
                if (ui[key]) el.innerText = ui[key];
            });
            document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                const key = el.getAttribute('data-i18n-placeholder');
                if (ui[key]) el.setAttribute('placeholder', ui[key]);
            });
        }

        async function changeLanguage(newLang) {
            localStorage.setItem('memoria_lang', newLang);
            applyI18n(newLang);
            // Re-render dynamic data views so cards/badges reflect the selected language immediately
            if (typeof currentSettingsData !== 'undefined' && currentSettingsData) {
                renderApiKeysCards(currentSettingsData);
            }
            if (!document.getElementById('panel-entities')?.classList.contains('hidden')) {
                loadEntities();
            }
            if (!document.getElementById('panel-decisions')?.classList.contains('hidden')) {
                loadDecisions();
                loadTimeline();
            }
            if (!document.getElementById('panel-vault')?.classList.contains('hidden')) {
                loadVault();
            }
            try {
                await fetch('/api/i18n/lang', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ lang: newLang })
                });
            } catch (e) {
                console.error(e);
            }
        }

        function useQuickI18nPrompt(key) {
            const bundle = (window.i18nBundles && window.i18nBundles[window.currentLang]) || {};
            const ui = bundle.ui || {};
            const fallback = key === 'quick_inventory_query'
                ? 'What equipment, hardware, and software do I currently own?'
                : 'What key technical and hardware decisions have I made recently?';
            useQuickPrompt(ui[key] || fallback);
        }

        async function reindexEmbeddings() {
            const btn = document.getElementById('btn-reindex-embeddings');
            if (!btn) return;
            btn.disabled = true;
            const origText = btn.innerHTML;
            btn.innerHTML = '<span>⏳ Re-Indexing...</span>';
            try {
                const res = await fetch('/api/embeddings/reindex', { method: 'POST' });
                const data = await res.json();
                if (data.status === 'success') {
                    const badge = document.getElementById('embedding-engine-badge');
                    if (badge && data.engine) {
                        badge.innerText = `(${data.engine.active_backend}: ${data.reindexed_chunks} chunks)`;
                    }
                    alert(`Re-indexed ${data.reindexed_chunks} chunks (${data.engine.active_backend})`);
                }
            } catch (e) {
                alert('Error re-indexing embeddings: ' + e);
            } finally {
                btn.disabled = false;
                btn.innerHTML = origText;
            }
        }

        async function loadJevSettings() {
            try {
                const res = await fetch('/api/jev/status');
                if (!res.ok) return;
                const data = await res.json();
                const toggle = document.getElementById('jev-enabled-toggle');
                const modelInput = document.getElementById('jev-model-input');
                const threshInput = document.getElementById('jev-threshold-input');
                const badge = document.getElementById('jev-status-badge');
                if (toggle) toggle.checked = !!data.enabled;
                if (modelInput && data.model) modelInput.value = data.model;
                if (threshInput && data.threshold !== undefined) threshInput.value = data.threshold;
                if (badge) {
                    if (data.active) {
                        badge.className = "text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30 font-mono";
                        badge.innerText = `Active (${data.model})`;
                    } else if (data.enabled && !data.api_key_configured) {
                        badge.className = "text-[11px] px-2 py-0.5 rounded bg-amber-500/15 text-amber-400 border border-amber-500/30 font-mono";
                        badge.innerText = "Enabled (Missing OpenRouter/Jev Key → Local Fallback)";
                    } else {
                        badge.className = "text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700 font-mono";
                        badge.innerText = "Disabled (Zero-Latency Local Fallback)";
                    }
                }
            } catch (e) {
                console.warn("Failed to load Jev settings", e);
            }
        }

        async function saveJevSettings() {
            const enabled = document.getElementById('jev-enabled-toggle')?.checked || false;
            const model = document.getElementById('jev-model-input')?.value || 'typesafe/jev-1.13';
            const threshold = parseFloat(document.getElementById('jev-threshold-input')?.value || '0.55');
            const api_key = document.getElementById('jev-apikey-input')?.value || '';
            try {
                await fetch('/api/jev/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled, model, threshold, api_key })
                });
                await loadJevSettings();
                const out = document.getElementById('jev-test-output');
                if (out) {
                    out.classList.remove('hidden');
                    out.innerText = `Jev System 1 configuration saved (enabled=${enabled}, model=${model}, threshold=${threshold}).`;
                }
            } catch (e) {
                alert('Error saving Jev settings: ' + e);
            }
        }

        async function testJevRouter() {
            const out = document.getElementById('jev-test-output');
            if (out) {
                out.classList.remove('hidden');
                out.innerText = "⏳ Testing System 1 decision router (`Choice`, `Noul`, `Score`)...";
            }
            try {
                const res = await fetch('/api/jev/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ query: "Which audio interface in my inventory is best for recording electric guitar?" })
                });
                const data = await res.json();
                if (out) {
                    out.innerText = `Engine used: ${data.decision.engine} | Mode: ${data.decision.mode} | Category: ${data.decision.category} | Strict Owned Noul: ${data.decision.strict_owned_only}`;
                }
                await loadJevSettings();
            } catch (e) {
                if (out) out.innerText = "Error testing router: " + e;
            }
        }

        // --- Multi-Theme Engine & Custom Theme Studio (Issue #20) ---
