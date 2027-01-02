        async function openModal(convId) {
            try {
                const res = await fetch(`/api/conversations/${convId}`);
                if (!res.ok) {
                    alert(await extractApiError(res, 'Unable to load conversation'));
                    return;
                }
                const data = await res.json();
                document.getElementById('modal-title').innerText = data.title;
                document.getElementById('modal-meta').innerText = `${(data.provider || '').toUpperCase()} • ${data.created_at || ''}`;

                const mBox = document.getElementById('modal-messages');
                mBox.innerHTML = '';
                (data.messages || []).forEach(m => {
                    const d = document.createElement('div');
                    const isUser = m.role === 'user';
                    d.className = `p-3 rounded-xl text-xs space-y-1 ${isUser ? 'bg-emerald-950/30 border border-emerald-500/20 mr-8' : 'bg-[#10141d] border border-cardborder ml-8'}`;
                    d.innerHTML = `
                        <div class="flex justify-between font-bold ${isUser ? 'text-emerald-400' : 'text-indigo-400'}">
                            <span class="flex items-center gap-1.5">${isUser ? svgIcon('user', 'w-3.5 h-3.5 text-slate-400') + ' ' + tr('user_you', 'You') : svgIcon('bot', 'w-3.5 h-3.5 text-emerald-400') + ' ' + escapeHtml((data.provider || '').toUpperCase())}</span>
                            <span class="text-[10px] text-slate-500 font-normal">${escapeHtml((m.ts || '').slice(0, 19).replace('T', ' '))}</span>
                        </div>
                        <div class="text-slate-200 leading-relaxed whitespace-pre-wrap">${escapeHtml(m.content)}</div>
                    `;
                    mBox.appendChild(d);
                });

                document.getElementById('conv-modal').classList.remove('hidden');
            } catch (err) {
                alert('Errore apertura conversazione: ' + err);
            }
        }

        function closeModal(modalId) {
            document.getElementById(modalId).classList.add('hidden');
            if (modalId === 'statement-modal' || modalId === 'decision-modal') resetReviewEdit(modalId);
        }

        function fileSelected(input) {
            if (input.files && input.files[0]) {
                document.getElementById('upload-label').innerText = 'Selezionato: ' + input.files[0].name;
            }
        }

        function initIngestDropzone() {
            const dz = document.getElementById('upload-dropzone');
            const input = document.getElementById('file-upload-input');
            if (!dz || !input || dz.dataset.dndBound === '1') return;
            dz.dataset.dndBound = '1';
            ['dragenter', 'dragover'].forEach((ev) => {
                dz.addEventListener(ev, (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    dz.classList.add('border-emerald-500');
                });
            });
            ['dragleave', 'drop'].forEach((ev) => {
                dz.addEventListener(ev, (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    dz.classList.remove('border-emerald-500');
                });
            });
            dz.addEventListener('drop', (e) => {
                const files = e.dataTransfer?.files;
                if (!files || !files.length) return;
                try {
                    const dt = new DataTransfer();
                    dt.items.add(files[0]);
                    input.files = dt.files;
                } catch (_) {
                    // Fallback when DataTransfer constructor is unavailable
                }
                fileSelected(input);
            });
        }
        window.addEventListener('DOMContentLoaded', initIngestDropzone);

        async function handleUpload(e) {
            e.preventDefault();
            const form = document.getElementById('upload-form');
            const fileInput = document.getElementById('file-upload-input');
            if (!fileInput.files[0]) {
                alert('Seleziona prima un file!');
                return;
            }

            const btn = document.getElementById('btn-upload');
            btn.innerText = 'Ingestione in corso...';
            btn.disabled = true;

            const formData = new FormData(form);
            try {
                const res = await fetch('/api/ingest', { method: 'POST', body: formData });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Errore caricamento'));
                    return;
                }
                const data = await res.json();
                const updatedPart = data.updated ? `\nAggiornate: ${data.updated}` : '';
                const conflictPart = data.conflicts_count ? `\nConflitti append-only saltati: ${data.conflicts_count}` : '';
                alert(`Ingestione completata!\nImportate: ${data.imported ?? 0}${updatedPart}\nSaltate: ${data.skipped ?? 0}${conflictPart}`);
                fetchStats();
                switchTab('vault');
            } catch (err) {
                alert('Errore caricamento: ' + err);
            } finally {
                btn.innerText = tr('btn_upload', 'Upload & Index');
                btn.disabled = false;
            }
        }

        async function triggerDropScan() {
            try {
                const res = await fetch('/api/ingest/scan', { method: 'POST' });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Scansione drop folder fallita'));
                    return;
                }
                const data = await res.json();
                const count = Array.isArray(data.processed) ? data.processed.length : 0;
                alert(`Scansione drop folder completata!\nElaborati: ${count} file.`);
                fetchStats();
            } catch (err) {
                alert('Errore scansione drop folder: ' + err);
            }
        }

        // --- Batch Enrich Controller (Issue #2) ---

        async function checkEnrichStatus() {
            try {
                const res = await fetch('/api/enrich/status');
                const s = await res.json();

                const isRunning = s.is_running;
                const pill = document.getElementById('enrich-running-pill');
                pill.innerText = isRunning ? 'In Esecuzione...' : 'Inattivo';
                pill.className = isRunning
                    ? 'text-[10px] bg-emerald-500/20 text-emerald-400 border border-emerald-500/40 px-2 py-0.5 rounded font-mono uppercase animate-pulse'
                    : 'text-[10px] bg-slate-800 text-slate-400 px-2 py-0.5 rounded font-mono uppercase';

                const unenriched = s.unenriched_count !== undefined ? s.unenriched_count : 0;
                const totalConvs = s.total_conversations !== undefined ? s.total_conversations : 0;
                const enriched = s.enriched_count !== undefined ? s.enriched_count : Math.max(0, totalConvs - unenriched);

                const pendingBadge = document.getElementById('enrich-pending-badge');
                if (pendingBadge) {
                    pendingBadge.innerText = `${unenriched} in attesa / ${totalConvs} totali`;
                }
                const statUnenriched = document.getElementById('enrich-stat-unenriched');
                if (statUnenriched) statUnenriched.innerText = unenriched;
                const statTotal = document.getElementById('enrich-stat-total');
                if (statTotal) statTotal.innerText = totalConvs;
                const statEnriched = document.getElementById('enrich-stat-enriched');
                if (statEnriched) statEnriched.innerText = enriched;

                document.getElementById('enrich-progress-text').innerText = `${s.processed} / ${s.total_to_process}`;
                const pct = s.total_to_process > 0 ? Math.round((s.processed / s.total_to_process) * 100) : 0;
                document.getElementById('enrich-progress-bar').style.width = `${pct}%`;
                document.getElementById('enrich-stat-facts').innerText = s.new_facts;
                document.getElementById('enrich-stat-decisions').innerText = s.new_decisions;
                const relEl = document.getElementById('enrich-stat-relations');
                if (relEl) relEl.innerText = s.new_relations || 0;
                document.getElementById('enrich-model-name').innerText = s.extractor_model || 'heuristics';
                document.getElementById('enrich-current-conv').innerText = s.current_conversation ? `Attuale: "${s.current_conversation}"` : '';

                const errBanner = document.getElementById('enrich-error-banner');
                if (errBanner) {
                    if (s.error) {
                        errBanner.innerText = `Errore arricchimento: ${s.error}`;
                        errBanner.classList.remove('hidden');
                    } else {
                        errBanner.classList.add('hidden');
                    }
                }

                document.getElementById('btn-start-enrich').disabled = isRunning;
                document.getElementById('btn-stop-enrich').disabled = !isRunning;

                if (!isRunning && enrichPollInterval) {
                    clearInterval(enrichPollInterval);
                    enrichPollInterval = null;
                    fetchStats();
                }
            } catch (e) {
                console.error(e);
            }
        }

        async function startEnrich(rebuild = false) {
            if (rebuild && !confirm('ATTENZIONE: --rebuild rigenera la conoscenza estratta dalle conversazioni con il modello attuale, preservando i fatti e le decisioni manuali o USER_CONFIRMED. Continuare?')) {
                return;
            }

            const limitInput = document.getElementById('enrich-limit-input');
            const limitVal = limitInput && limitInput.value ? parseInt(limitInput.value, 10) : null;

            try {
                const res = await fetch('/api/enrich/start', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ rebuild, limit: limitVal, delay: 0.1 })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Impossibile avviare arricchimento'));
                    return;
                }
                await res.json();
                checkEnrichStatus();
                if (!enrichPollInterval) {
                    enrichPollInterval = setInterval(checkEnrichStatus, 1500);
                }
            } catch (err) {
                alert('Errore avvio arricchimento: ' + err);
            }
        }

        async function stopEnrich() {
            try {
                const res = await fetch('/api/enrich/stop', { method: 'POST' });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Impossibile fermare arricchimento'));
                    return;
                }
                checkEnrichStatus();
            } catch (err) {
                alert('Errore arresto arricchimento: ' + err);
            }
        }

        // --- Settings Management (Issue #7) ---
        let currentSettingsData = null;

