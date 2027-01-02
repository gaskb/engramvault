        // Initialize currentLang from <html lang="..."> without inline scripts (#83 CSP)
        window.currentLang = window.currentLang || document.documentElement.getAttribute('lang') || 'en';

        // --- SVG Icon Helper (gaskb_style) ---
        function svgIcon(name, cls = 'w-4 h-4') {
            return `<svg class="${cls} inline-block shrink-0" fill="none" stroke="currentColor"><use href="#icon-${name}"></use></svg>`;
        }

        let currentMode = 'auto';
        let enrichPollInterval = null;

        function escapeHtml(str) {
            if (str === null || str === undefined) return '';
            return String(str)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        }

        async function extractApiError(res, fallback = 'Request failed') {
            try {
                const data = await res.json();
                return data?.detail || data?.message || data?.error || `${fallback} (HTTP ${res.status})`;
            } catch (_) {
                return `${fallback} (HTTP ${res.status})`;
            }
        }

        async function copyToClipboard(text, successMsg = 'Copied to clipboard!') {
            if (!text) return false;
            try {
                if (navigator.clipboard && window.isSecureContext) {
                    await navigator.clipboard.writeText(text);
                    if (successMsg) alert(successMsg);
                    return true;
                }
            } catch (_) {
                // Fall back to execCommand for plain HTTP LAN origins (#76)
            }
            try {
                const ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.top = '-9999px';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                ta.setSelectionRange(0, text.length);
                const ok = document.execCommand('copy');
                document.body.removeChild(ta);
                if (ok && successMsg) alert(successMsg);
                return ok;
            } catch (err) {
                alert('Copy failed: ' + err);
                return false;
            }
        }

        async function fetchStats() {
            try {
                const res = await fetch('/api/stats');
                const data = await res.json();
                const elConvs = document.getElementById('stat-convs');
                const elFacts = document.getElementById('stat-facts');
                const elDecs = document.getElementById('stat-decisions');
                const elChunks = document.getElementById('stat-chunks');
                if (elConvs) elConvs.innerText = data.conversations || 0;
                if (elFacts) elFacts.innerText = data.verified_facts ?? data.facts ?? 0;
                const reviewBadge = document.getElementById('review-queue-badge');
                if (reviewBadge) {
                    reviewBadge.textContent = String(data.pending_verification || 0);
                    reviewBadge.classList.toggle('hidden', !data.pending_verification);
                }
                if (elDecs) elDecs.innerText = data.decisions || 0;
                if (elChunks) elChunks.innerText = data.chunks || data.embeddings || 0;
            } catch (e) {
                console.error(e);
            }
        }
        const loadStats = fetchStats;
        window.loadStats = fetchStats;

        function toggleSidebarCollapse() {
            const sidebar = document.getElementById('app-sidebar');
            const icon = document.getElementById('sidebar-collapse-icon');
            if (!sidebar) return;
            sidebar.classList.toggle('collapsed');
            const isCollapsed = sidebar.classList.contains('collapsed');
            if (icon) icon.innerText = isCollapsed ? '⇥' : '⇤';
            localStorage.setItem('gaskb_sidebar_collapsed', isCollapsed ? '1' : '0');
        }

        function toggleMobileNav(forceOpen) {
            const panel = document.getElementById('sidebar-nav-panel');
            const toggleBtn = document.getElementById('mobile-nav-toggle');
            const icon = document.getElementById('mobile-nav-icon');
            if (!panel) return;
            const shouldOpen = typeof forceOpen === 'boolean' ? forceOpen : panel.classList.contains('hidden');
            panel.classList.toggle('hidden', !shouldOpen);
            if (toggleBtn) toggleBtn.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
            if (icon) icon.innerHTML = shouldOpen ? '<use href="#icon-x"></use>' : '<use href="#icon-menu"></use>';
        }

        window.addEventListener('keydown', (e) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
                e.preventDefault();
                switchTab('ask');
                const q = document.getElementById('query-input');
                if (q) q.focus();
            } else if (e.key === 'Escape') {
                ['conv-modal', 'decision-modal', 'statement-modal', 'relation-modal', 'memory-block-modal', 'custom-theme-modal'].forEach((mid) => {
                    const el = document.getElementById(mid);
                    if (el && !el.classList.contains('hidden') && typeof closeModal === 'function') {
                        closeModal(mid);
                    }
                });
                document.getElementById('theme-popover-menu')?.classList.add('hidden');
            }
        });

        // Strict CSP delegated UI event dispatcher (zero inline on* handlers, #83)
        function initDelegatedUiEvents() {
            if (window._delegatedUiEventsBound) return;
            window._delegatedUiEventsBound = true;

            const CLICK_ACTIONS = {
                switchTab: (el) => switchTab(el.dataset.arg),
                toggleMobileNav: () => toggleMobileNav(),
                toggleSidebarCollapse: () => toggleSidebarCollapse(),
                openQuickstart: () => { toggleOnboardingBanner(true); toggleMobileNav(false); },
                closeOnboarding: () => toggleOnboardingBanner(false),
                logoutSession: () => logoutSession(),
                toggleThemeMenu: () => toggleThemeMenu(),
                toggleTheme: () => toggleTheme(),
                openCustomThemeModal: () => openCustomThemeModal(),
                loadDemoDatasetFromWizard: () => loadDemoDatasetFromWizard(),
                copyMcpConfigSnippet: () => copyMcpConfigSnippet(),
                dismissShareBanner: () => dismissShareBanner(),
                submitQuery: () => submitQuery(),
                saveShareAsFact: () => saveShareAsFact(),
                saveShareAsDecision: () => saveShareAsDecision(),
                setQueryMode: (el) => setQueryMode(el.dataset.arg),
                useQuickI18nPrompt: (el) => useQuickI18nPrompt(el.dataset.arg),
                switchKnowledgeView: (el) => switchKnowledgeView(el.dataset.arg),
                openNewStatementModal: () => openNewStatementModal(),
                openNewRelationModal: () => openNewRelationModal(),
                openMemoryBlockModal: () => openMemoryBlockModal(),
                clearDecisionsSearch: () => clearDecisionsSearch(),
                openNewDecisionModal: () => openNewDecisionModal(),
                loadMoreDecisions: () => loadMoreDecisions(),
                clearVaultSearch: () => clearVaultSearch(),
                loadMoreVault: () => loadMoreVault(),
                deleteCurrentVaultConversation: () => deleteCurrentVaultConversation(),
                expandActiveVaultModal: () => { if (window.activeVaultConvId) openModal(window.activeVaultConvId); },
                triggerUploadInput: (_el, e) => {
                    const input = document.getElementById('file-upload-input');
                    if (input && e.target !== input) input.click();
                },
                triggerDropScan: () => triggerDropScan(),
                startEnrich: (el) => startEnrich(el.dataset.arg === 'true'),
                stopEnrich: () => stopEnrich(),
                reindexEmbeddings: () => reindexEmbeddings(),
                refreshAllModelsFromApi: () => refreshAllModelsFromApi(),
                saveActiveSelection: () => saveActiveSelection(),
                refreshModelsFromApi: () => refreshModelsFromApi(),
                promptCustomModel: () => promptCustomModel(),
                testActiveConnection: () => testActiveConnection(),
                saveAllApiKeys: () => saveAllApiKeys(),
                testJevRouter: () => testJevRouter(),
                saveJevSettings: () => saveJevSettings(),
                saveSecuritySettings: () => saveSecuritySettings(),
                createAgentCredential: () => createAgentCredential(),
                copyApiToken: () => copyApiToken(),
                regenerateApiToken: () => regenerateApiToken(),
                createAdminBackup: () => createAdminBackup(),
                closeModal: (el) => closeModal(el.dataset.arg),
                exportCustomThemeJson: () => exportCustomThemeJson(),
                importCustomThemeJson: () => importCustomThemeJson(),
                loadReviewQueue: (el) => loadReviewQueue(el.dataset.arg, el.dataset.offset !== undefined ? Number(el.dataset.offset) : 0),
                submitReview: (el) => (el.dataset.index !== undefined ? submitReview(el.dataset.arg, Number(el.dataset.index)) : submitReview(el.dataset.arg)),
                openReviewSource: (el) => openReviewSource(Number(el.dataset.index)),
                resolveConflictChoice: (el) => resolveConflictChoice(Number(el.dataset.index), el.dataset.arg),
                updateReviewDecisionAt: (el) => updateReviewDecisionAt(Number(el.dataset.index), el.dataset.arg),
                editReview: (el) => editReview(Number(el.dataset.index)),
            };

            const CHANGE_ACTIONS = {
                changeLanguage: (el) => changeLanguage(el.value),
                loadEntities: () => loadEntities(),
                loadDecisions: (el) => loadDecisions(el.dataset.arg === 'true'),
                loadVault: (el) => loadVault(el.dataset.arg === 'true'),
                fileSelected: (el) => fileSelected(el),
                onProviderSelectChange: () => onProviderSelectChange(),
                onReviewAuthorChange: (el) => onReviewAuthorChange(el.value),
                onReviewToggleClaims: (el) => onReviewToggleClaims(el.checked),
                updateReviewSelection: () => updateReviewSelection(),
            };

            const INPUT_ACTIONS = {
                debounceDecisionsSearch: () => debounceDecisionsSearch(),
                debounceVaultSearch: () => debounceVaultSearch(),
                previewCustomTheme: () => previewCustomTheme(),
                updateBlockCharCounter: () => updateBlockCharCounter(),
                onReviewSearchInput: (el) => onReviewSearchInput(el.value),
            };

            const SUBMIT_ACTIONS = {
                handleUpload: (_el, e) => handleUpload(e),
                saveCustomTheme: (_el, e) => saveCustomTheme(e),
                handleCreateDecision: (_el, e) => handleCreateDecision(e),
                handleCreateStatement: (_el, e) => handleCreateStatement(e),
                handleCreateRelation: (_el, e) => handleCreateRelation(e),
                handleSaveMemoryBlock: (_el, e) => handleSaveMemoryBlock(e),
            };

            document.addEventListener('click', (e) => {
                const el = e.target.closest('[data-click]');
                if (!el || el.disabled) return;
                const fn = CLICK_ACTIONS[el.dataset.click];
                if (fn) fn(el, e);
            });

            document.addEventListener('change', (e) => {
                const el = e.target.closest('[data-change]');
                if (!el) return;
                const fn = CHANGE_ACTIONS[el.dataset.change];
                if (fn) fn(el, e);
            });

            document.addEventListener('input', (e) => {
                const el = e.target.closest('[data-input]');
                if (!el) return;
                const fn = INPUT_ACTIONS[el.dataset.input];
                if (fn) fn(el, e);
            });

            document.addEventListener('submit', (e) => {
                const form = e.target.closest('form[data-submit]');
                if (!form) return;
                const fn = SUBMIT_ACTIONS[form.dataset.submit];
                if (fn) fn(form, e);
            });

            document.addEventListener('keydown', (e) => {
                if (e.key !== 'Enter') return;
                const el = e.target.closest('[data-enter]');
                if (!el) return;
                e.preventDefault();
                const fn = CLICK_ACTIONS[el.dataset.enter];
                if (fn) fn(el, e);
            });
        }
        window.addEventListener('DOMContentLoaded', initDelegatedUiEvents);

        function toggleTheme() {
            const html = document.documentElement;
            const isDark = html.classList.contains('dark') || html.getAttribute('data-theme') === 'dark';
            const nextTheme = isDark ? 'light' : 'dark';
            html.setAttribute('data-theme', nextTheme);
            if (nextTheme === 'dark') {
                html.classList.add('dark');
                const icon = document.getElementById('theme-toggle-icon');
                if (icon) icon.innerHTML = '<use href="#icon-moon"></use>';
            } else {
                html.classList.remove('dark');
                const icon = document.getElementById('theme-toggle-icon');
                if (icon) icon.innerHTML = '<use href="#icon-sun"></use>';
            }
            localStorage.setItem('gaskb_theme', nextTheme);
            if (window.activeThemeObj) {
                applyThemeVariables(window.activeThemeObj, nextTheme);
            }
        }

        function switchTab(tabId) {
            document.querySelectorAll('.tab-content').forEach(el => el.classList.add('hidden'));
            document.querySelectorAll('.tab-item, .tab-btn').forEach(el => {
                el.classList.remove('active', 'bg-emerald-500', 'text-white');
                el.classList.add('text-slate-400');
            });

            const targetSection = document.getElementById(`tab-${tabId}`);
            if (targetSection) targetSection.classList.remove('hidden');

            const btn = document.getElementById(`tab-btn-${tabId}`);
            if (btn) {
                btn.classList.add('active');
                btn.classList.remove('text-slate-400');
            }

            document.querySelectorAll('.mobile-nav-item').forEach(el => el.classList.remove('active'));
            const mobileBtn = document.getElementById(`mobile-tab-btn-${tabId}`);
            if (mobileBtn) mobileBtn.classList.add('active');
            toggleMobileNav(false);

            if (tabId === 'knowledge') {
                if (!document.getElementById('relations-container')?.classList.contains('hidden') && typeof loadRelations === 'function') {
                    loadRelations();
                } else if (!document.getElementById('review-queue-container')?.classList.contains('hidden') && typeof loadReviewQueue === 'function') {
                    loadReviewQueue();
                } else if (!document.getElementById('memory-blocks-container')?.classList.contains('hidden') && typeof loadMemoryBlocks === 'function') {
                    loadMemoryBlocks();
                } else {
                    loadEntities();
                }
            }
            if (tabId === 'decisions') { loadDecisions(); loadTimeline(); }
            if (tabId === 'vault') loadVault();
            if (tabId === 'import') { checkEnrichStatus(); loadEmbeddingStatus(); }
            if (tabId === 'settings') { loadSettings(); loadEmbeddingStatus(); if (typeof loadBackupsList === 'function') loadBackupsList(); }
        }

        function setQueryMode(mode) {
            currentMode = mode;
            document.querySelectorAll('.mode-btn').forEach(btn => {
                btn.className = 'mode-btn px-2.5 py-1 rounded-md bg-[#10141d] text-slate-400 border border-cardborder hover:text-white';
            });
            document.getElementById(`mode-${mode}`).className = 'mode-btn px-2.5 py-1 rounded-md bg-emerald-500/20 text-emerald-400 border border-emerald-500/40';
        }

        function useQuickPrompt(text) {
            document.getElementById('query-input').value = text;
            submitQuery();
        }

        function safeHref(href) {
            const raw = String(href || '').trim();
            if (/^(https?:\/\/|mailto:|\/)/i.test(raw)) {
                return encodeURI(raw);
            }
            return '#';
        }

        function safeDomId(val) {
            return String(val || '').replace(/[^A-Za-z0-9_-]/g, '');
        }

        function renderMarkdown(mdText, sources = [], facts = [], evidence = []) {
            if (!mdText) return '';

            // Build map of conversation titles to conversation IDs
            const convMap = Object.create(null);
            const allowedIds = new Set((evidence || []).map(row => row.conversation_id).filter(Boolean));
            (sources || []).forEach(s => {
                if (s.conv_title && s.conversation_id) {
                    convMap[s.conv_title.toLowerCase().trim()] = s.conversation_id;
                    allowedIds.add(s.conversation_id);
                }
            });
            (facts || []).forEach(f => {
                const title = f.conversation_title;
                const cid = f.source_conversation_id;
                if (title && cid) {
                    convMap[title.toLowerCase().trim()] = cid;
                    allowedIds.add(cid);
                }
            });

            // Convert pseudo-links like [Inventario studio e audiocassette vintage] or [Fonte: Titolo Chat] into [Title](#conv-ID)
            let processed = mdText.replace(/\[([^\]\n]+)\](?!\()/g, (match, title) => {
                const cleanTitle = title.replace(/^(Fonte:\s*|Source:\s*)/i, '').trim();
                const matchedId = convMap[cleanTitle.toLowerCase()] || convMap[title.toLowerCase()];
                if (matchedId) {
                    return `[${title}](#conv-${matchedId})`;
                }
                return match;
            });

            // If marked.js AND DOMPurify are available, use them with safe link renderer
            if (window.marked && typeof window.marked.parse === 'function' && window.DOMPurify) {
                const renderer = new marked.Renderer();
                
                renderer.link = function(hrefObj) {
                    let href = typeof hrefObj === 'object' ? hrefObj.href : hrefObj;
                    let text = typeof hrefObj === 'object' ? hrefObj.text : arguments[2];
                    href = href || '';

                    let convId = null;
                    if (href.startsWith('#conv-')) {
                        convId = href.replace('#conv-', '');
                    } else if (href.startsWith('conversation://')) {
                        convId = href.replace('conversation://', '');
                    } else {
                        const cleanText = (text || '').toLowerCase().replace(/^(fonte:\s*)/i, '').trim();
                        if (convMap[cleanText]) convId = convMap[cleanText];
                    }

                    if (convId) {
                        if (!allowedIds.has(convId) || safeDomId(convId) !== convId) return escapeHtml(text);
                        const cleanId = safeDomId(convId);
                        return `<a href="#conv-${cleanId}" class="citation-link" title="Fai clic per aprire la chat originale">${svgIcon('file-text', 'w-3 h-3 text-slate-400')} <span>${escapeHtml(text)}</span> <span class="opacity-70">${svgIcon('arrow-right', 'w-2.5 h-2.5')}</span></a>`;
                    }
                    return `<a href="${safeHref(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(text)}</a>`;
                };

                try {
                    const rawHtml = marked.parse(processed, { renderer: renderer, gfm: true, breaks: true });
                    return DOMPurify.sanitize(rawHtml, { ADD_ATTR: ['target'], FORBID_TAGS: ['img', 'iframe', 'object', 'embed', 'audio', 'video', 'source', 'track', 'style'], FORBID_ATTR: ['style'] });
                } catch (err) {
                    console.warn('Marked parse error, using fallback:', err);
                }
            }

            // Fallback parser if CDN is unreachable
            return fallbackParseMarkdown(processed, allowedIds);
        }

        function fallbackParseMarkdown(text, allowedIds = new Set()) {
            let html = text
                .replace(/&(?!#(?:[0-9]+|x[0-9a-f]+);)/gi, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;');

            // Headers
            html = html.replace(/^### (.*$)/gim, '<h3>$1</h3>');
            html = html.replace(/^## (.*$)/gim, '<h2>$1</h2>');
            html = html.replace(/^# (.*$)/gim, '<h1>$1</h1>');

            // Blockquotes
            html = html.replace(/^\> (.*$)/gim, '<blockquote>$1</blockquote>');

            // Bold & Italic
            html = html.replace(/\*\*(.*?)\*\*/gim, '<strong>$1</strong>');
            html = html.replace(/\*(.*?)\*/gim, '<em>$1</em>');

            // Links with #conv- (strictly sanitize ID characters)
            html = html.replace(/\[(.*?)\]\(#conv-([A-Za-z0-9_-]+)\)/gim, (match, label, id) => allowedIds.has(id) ? `<a href="#conv-${id}" class="citation-link">${label}</a>` : label);
            html = html.replace(/\[(.*?)\]\((https?:\/\/.*?)\)/gim, (match, label, href) => `<a href="${escapeHtml(safeHref(href))}" target="_blank" rel="noopener noreferrer">${label}</a>`);

            // Unordered list items
            html = html.replace(/^\s*[-•]\s+(.*$)/gim, '<li>$1</li>');

            // Paragraphs and breaks
            html = html.replace(/\n\n+/g, '</p><p>').replace(/\n/g, '<br>');
            return `<p>${html}</p>`;
        }

        async function submitQuery() {
            const query = document.getElementById('query-input').value.trim();
            if (!query) return;

            const btn = document.getElementById('btn-submit-query');
            btn.innerHTML = '<span>Ricerca...</span>';
            btn.disabled = true;

            const resBox = document.getElementById('query-result-box');
            resBox.classList.remove('hidden');
            document.getElementById('query-answer-content').innerHTML = '<div class="flex items-center gap-2 text-indigo-300 py-2"><span class="animate-spin text-base">⏳</span> Interrogazione in corso sulla memoria locale e sintesi con LLM...</div>';

            try {
                const res = await fetch('/api/query', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ query: query, mode: currentMode, lang: window.currentLang || 'en' })
                });
                if (!res.ok) {
                    const errMsg = await extractApiError(res, 'Query failed');
                    document.getElementById('result-mode-badge').innerText = `HTTP ${res.status}`;
                    document.getElementById('query-answer-content').innerHTML = `<div class="p-3 rounded-xl bg-rose-500/15 border border-rose-500/30 text-rose-300 text-xs">${escapeHtml(errMsg)}</div>`;
                    return;
                }
                const data = await res.json();

                document.getElementById('result-mode-badge').innerText = data.mode;

                let llmWarningBanner = '';
                if (data.llm_error) {
                    const provLabel = escapeHtml((data.llm_provider || 'LLM').toUpperCase());
                    const errMsg = escapeHtml(data.llm_error);
                    llmWarningBanner = `
                        <div id="llm-fallback-warning" class="mb-4 p-3 rounded-xl bg-amber-500/10 border border-amber-500/35 text-amber-200 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                            <div class="flex items-start gap-2 min-w-0">
                                <span class="shrink-0">⚠️</span>
                                <div class="min-w-0">
                                    <strong>Fallback locale attivo (${provLabel} non ha risposto):</strong>
                                    <span class="font-mono text-amber-300/90 break-all">${errMsg}</span>
                                </div>
                            </div>
                            <button type="button" data-click="switchTab" data-arg="settings" class="shrink-0 px-2.5 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 font-semibold transition">
                                Controlla Settings
                            </button>
                        </div>`;
                }

                const retrievalWarning = data.retrieval?.degraded ? `<div class="mb-3 p-3 rounded-xl text-xs" style="background:var(--md-surface-container);color:var(--md-on-surface)">${escapeHtml(tr('retrieval_degraded', 'Semantic search degraded'))}: ${escapeHtml(tr('embedding_reason_' + data.retrieval.reason, data.retrieval.reason || ''))}</div>` : '';
                llmWarningBanner += retrievalWarning;
                if (data.answer) {
                    document.getElementById('query-answer-content').innerHTML = llmWarningBanner + renderMarkdown(data.answer, data.sources, data.facts, data.evidence);
                } else if (data.results) {
                    let html = `### Trovati ${data.results.length} passaggi pertinenti:\n\n`;
                    data.results.forEach((h, idx) => {
                        html += `**[${idx+1}] ${h.provider.toUpperCase()} — "${h.conv_title}"** (${h.created_at.slice(0, 10)})\n` +
                                `> ${h.chunk_text.slice(0, 240)}...\n\n`;
                    });
                    document.getElementById('query-answer-content').innerHTML = llmWarningBanner + renderMarkdown(html, data.results, []);
                }

                const allowedCitations = new Set([
                    ...(data.evidence || []).map(row => row.conversation_id),
                    ...(data.sources || data.results || []).map(row => row.conversation_id),
                    ...(data.facts || []).map(row => row.source_conversation_id)
                ].filter(Boolean));
                const answerContent = document.getElementById('query-answer-content');
                answerContent.onclick = event => {
                    const link = event.target.closest('a[href^="#conv-"]');
                    if (!link) return;
                    event.preventDefault();
                    const id = link.getAttribute('href').slice(6);
                    if (allowedCitations.has(id)) openModal(id);
                };

                const sources = data.sources || data.results || [];
                const srcContainer = document.getElementById('query-sources-container');
                const srcList = document.getElementById('query-sources-list');
                srcList.innerHTML = '';

                if (sources.length > 0) {
                    srcContainer.classList.remove('hidden');
                    sources.slice(0, 4).forEach(s => {
                        const div = document.createElement('div');
                        const hasConv = !!s.conversation_id;
                        div.className = `p-3 bg-[#10141d] rounded-xl border border-cardborder text-xs ${hasConv ? 'cursor-pointer hover:border-indigo-500/50 hover:bg-slate-900/60 transition group' : ''}`;
                        if (hasConv) {
                            div.onclick = () => openModal(s.conversation_id);
                            div.title = 'Fai clic per aprire e leggere la conversazione originale completa';
                        }
                        div.innerHTML = `
                            <div class="flex items-center justify-between mb-1">
                                <div class="truncate">
                                    <span class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 uppercase font-mono mr-1 text-[10px]">${escapeHtml(s.provider)}</span>
                                    <span class="font-semibold text-white ${hasConv ? 'group-hover:text-indigo-300 transition' : ''}">${escapeHtml(s.conv_title)}</span>
                                </div>
                                ${hasConv ? '<span class="text-indigo-400 text-[10px] group-hover:translate-x-0.5 transition whitespace-nowrap ml-2 flex items-center gap-1">Leggi chat ' + svgIcon('arrow-right', 'w-2.5 h-2.5') + '</span>' : ''}
                            </div>
                            <p class="text-slate-400 mt-1 italic line-clamp-2">"${escapeHtml(s.chunk_text)}"</p>
                        `;
                        srcList.appendChild(div);
                    });
                } else {
                    srcContainer.classList.add('hidden');
                }

            } catch (e) {
                document.getElementById('query-answer-content').innerText = 'Errore durante la query: ' + e;
            } finally {
                btn.innerHTML = '<span>Chiedi</span>';
                btn.disabled = false;
            }
        }

        // --- Curation: Entities & Statements (Issue #5) ---

        let loadedCategories = [];

