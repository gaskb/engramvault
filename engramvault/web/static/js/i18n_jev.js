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
            const effLang = (lang || 'en').slice(0, 2).toLowerCase();
            window.currentLang = effLang;
            document.documentElement.lang = effLang;
            const bundle = (window.i18nBundles && window.i18nBundles[effLang]) || (window.i18nBundles && window.i18nBundles['en']);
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
            // Re-render only the currently visible tab so toggling language never fires extraneous API fetches (#76)
            if (
                !document.getElementById('tab-settings')?.classList.contains('hidden') &&
                typeof currentSettingsData !== 'undefined' && currentSettingsData
            ) {
                renderApiKeysCards(currentSettingsData);
            }
            if (!document.getElementById('tab-knowledge')?.classList.contains('hidden')) {
                if (!document.getElementById('relations-container')?.classList.contains('hidden') && typeof loadRelations === 'function') {
                    loadRelations();
                } else if (!document.getElementById('review-queue-container')?.classList.contains('hidden') && typeof loadReviewQueue === 'function') {
                    loadReviewQueue();
                } else if (!document.getElementById('memory-blocks-container')?.classList.contains('hidden') && typeof loadMemoryBlocks === 'function') {
                    loadMemoryBlocks();
                } else if (typeof loadEntities === 'function') {
                    loadEntities();
                }
            }
            if (!document.getElementById('tab-decisions')?.classList.contains('hidden')) {
                loadDecisions();
                loadTimeline();
            }
            if (!document.getElementById('tab-vault')?.classList.contains('hidden')) {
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

        let embeddingPoll = null;
        let embeddingRequest = 0;

        function renderEmbeddingStatus(data) {
            const job = data.reindex;
            const busy = data.worker_starting || job?.state === 'running';
            const counts = job && (busy || job.target_matches_current) ? job : (data.index || {});
            const state = data.worker_starting ? 'starting' : (job?.state || 'idle');
            const model = `${data.active_backend || '?'} / ${data.model_name || '?'}`;
            const configured = `${data.configured_mode || '?'} / ${data.configured_model || '?'}`;
            const target = job?.target ? ` · ${tr('embedding_target', 'Target')}: ${job.target.backend} / ${job.target.model}` : '';
            document.querySelectorAll('[data-embedding-panel]').forEach(panel => {
                panel.querySelector('[data-embedding-status]').textContent = `${tr('embedding_configured', 'Configured')}: ${configured} · ${tr('embedding_active', 'Active')}: ${model}${target} · ${tr('embedding_state_' + state, state)}`;
                const progress = panel.querySelector('[data-embedding-progress]');
                progress.max = counts.total || 1;
                progress.value = counts.completed || 0;
                panel.querySelector('[data-embedding-counts]').textContent = `${tr('embedding_completed', 'Completed')}: ${counts.completed || 0}/${counts.total || 0} · ${tr('embedding_pending', 'Pending')}: ${counts.pending || 0} · ${tr('embedding_failed', 'Failed')}: ${counts.failed || 0} · ${tr('embedding_unknown', 'Unknown legacy')}: ${counts.unknown || 0}`;
                const error = job?.error || data.error;
                panel.querySelector('[data-embedding-error]').textContent = error ? `${tr('embedding_degraded', 'Degraded')}: ${tr('embedding_reason_' + error, error)}` : '';
                const button = panel.querySelector('[data-embedding-reindex]');
                button.disabled = !!busy;
                button.textContent = busy ? tr('embedding_state_running', 'Re-indexing…') : ['paused','interrupted'].includes(state) ? tr('embedding_resume', 'Resume re-indexing') : tr('btn_reindex_embeddings', 'Re-Index Vault Embeddings');
            });
            return busy;
        }

        async function loadEmbeddingStatus() {
            clearTimeout(embeddingPoll);
            const request = ++embeddingRequest;
            try {
                const res = await fetch('/api/embeddings/status', {cache: 'no-store'});
                if (!res.ok) throw new Error(String(res.status));
                const data = await res.json();
                if (request === embeddingRequest && renderEmbeddingStatus(data)) {
                    embeddingPoll = setTimeout(loadEmbeddingStatus, 5000);
                }
            } catch (error) {
                if (request === embeddingRequest) {
                    document.querySelectorAll('[data-embedding-error]').forEach(el => {el.textContent = tr('embedding_status_error', 'Could not load embedding status');});
                    embeddingPoll = setTimeout(loadEmbeddingStatus, 5000);
                }
            }
        }

        async function reindexEmbeddings() {
            document.querySelectorAll('[data-embedding-reindex]').forEach(btn => {btn.disabled = true;});
            try {
                const res = await fetch('/api/embeddings/reindex?background=true', {method:'POST'});
                if (!res.ok) throw new Error(String(res.status));
                await loadEmbeddingStatus();
            } catch (error) {
                document.querySelectorAll('[data-embedding-error]').forEach(el => {el.textContent = tr('embedding_status_error', 'Could not start re-indexing');});
                document.querySelectorAll('[data-embedding-reindex]').forEach(btn => {btn.disabled = false;});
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
