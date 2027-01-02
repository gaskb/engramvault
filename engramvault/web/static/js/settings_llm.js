        async function loadSettingsSummary() {
            try {
                const res = await fetch('/api/settings');
                const data = await res.json();
                currentSettingsData = data;
                const badge = document.getElementById('header-active-llm');
                if (badge && data.active_provider) {
                    badge.innerText = `${data.active_provider.toUpperCase()} / ${data.active_model}`;
                }
            } catch (e) {
                console.error("Errore caricamento summary impostazioni:", e);
            }
        }

        async function loadSettings(selectedProvider = null) {
            try {
                const res = await fetch('/api/settings');
                const data = await res.json();
                currentSettingsData = data;

                const activeProv = selectedProvider || data.active_provider;
                const provSelect = document.getElementById('settings-provider-select');
                provSelect.innerHTML = '';

                Object.keys(data.providers).forEach(pKey => {
                    const p = data.providers[pKey];
                    const opt = document.createElement('option');
                    opt.value = pKey;
                    const statusText = p.is_configured ? '● Configurato' : '○ Non configurato';
                    opt.innerText = `${p.name} [${statusText}]`;
                    if (pKey === activeProv) opt.selected = true;
                    provSelect.appendChild(opt);
                });

                updateModelDropdown(activeProv);
                renderApiKeysCards(data);

                const badge = document.getElementById('header-active-llm');
                if (badge && data.active_provider) {
                    badge.innerText = `${data.active_provider.toUpperCase()} / ${data.active_model}`;
                }
            } catch (e) {
                console.error("Errore caricamento impostazioni:", e);
            }
        }

        function updateModelDropdown(provKey) {
            if (!currentSettingsData || !currentSettingsData.providers[provKey]) return;
            const p = currentSettingsData.providers[provKey];
            const modelSelect = document.getElementById('settings-model-select');
            modelSelect.innerHTML = '';

            const models = p.models || [];
            models.forEach(m => {
                const opt = document.createElement('option');
                opt.value = m;
                opt.innerText = m;
                if (m === p.active_model || (provKey === currentSettingsData.active_provider && m === currentSettingsData.active_model)) {
                    opt.selected = true;
                }
                modelSelect.appendChild(opt);
            });

            document.getElementById('model-count-hint').innerText = `${models.length} modelli disponibili`;

            const hint = document.getElementById('provider-configured-hint');
            if (p.is_configured) {
                hint.innerHTML = `<span class="text-emerald-400 flex items-center gap-1">${svgIcon('check', 'w-3.5 h-3.5')} Provider configurato e pronto all'uso.</span>`;
            } else {
                hint.innerHTML = `<span class="text-amber-400 flex items-center gap-1">${svgIcon('alert-triangle', 'w-3.5 h-3.5')} Chiave API mancante. Inseriscila nella sezione sottostante per abilitare le chiamate.</span>`;
            }
        }

        function onProviderSelectChange() {
            const provKey = document.getElementById('settings-provider-select').value;
            updateModelDropdown(provKey);
            document.getElementById('test-result-box').classList.add('hidden');
        }

        async function saveActiveSelection() {
            const prov = document.getElementById('settings-provider-select').value;
            const model = document.getElementById('settings-model-select').value;
            const btn = document.getElementById('btn-save-active-llm');

            btn.disabled = true;
            btn.innerHTML = '<span>Salvataggio...</span>';

            try {
                const res = await fetch('/api/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ active_provider: prov, active_model: model })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Errore salvataggio impostazioni'));
                    btn.disabled = false;
                    btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('save', 'w-3.5 h-3.5')} Salva Predefinito</span>`;
                    return;
                }
                const data = await res.json();
                if (data.status === 'success') {
                    currentSettingsData = data.settings;
                    const badge = document.getElementById('header-active-llm');
                    if (badge) {
                        badge.innerText = `${prov.toUpperCase()} / ${model}`;
                    }
                    btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('check', 'w-3.5 h-3.5 text-emerald-400')} Salvato!</span>`;
                    setTimeout(() => {
                        btn.disabled = false;
                        btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('save', 'w-3.5 h-3.5')} Salva Predefinito</span>`;
                    }, 1800);
                } else {
                    alert(data.detail || data.message || 'Errore salvataggio impostazioni');
                    btn.disabled = false;
                    btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('save', 'w-3.5 h-3.5')} Salva Predefinito</span>`;
                }
            } catch (e) {
                alert('Errore salvataggio: ' + e);
                btn.disabled = false;
                btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('save', 'w-3.5 h-3.5')} Salva Predefinito</span>`;
            }
        }

        async function refreshModelsFromApi() {
            const prov = document.getElementById('settings-provider-select').value;
            const btn = document.getElementById('btn-refresh-models');
            btn.disabled = true;
            btn.innerHTML = '<span>⏳ Recupero...</span>';

            try {
                const res = await fetch('/api/settings/models/refresh', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: prov })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Errore recupero modelli'));
                    return;
                }
                const data = await res.json();
                if (data.status === 'success') {
                    alert(`Aggiornamento completato: trovati ${data.count} modelli dall'API per ${prov.toUpperCase()}!`);
                    await loadSettings(prov);
                } else if (data.status === 'warning') {
                    alert(`Nessun modello trovato dall'API: ${data.message || ''}`);
                } else {
                    alert(`Errore recupero modelli: ${data.message}`);
                }
            } catch (e) {
                alert('Errore chiamata API: ' + e);
            } finally {
                btn.disabled = false;
                btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('refresh', 'w-3.5 h-3.5')} Aggiorna</span>`;
            }
        }

        async function refreshAllModelsFromApi() {
            const btn = document.getElementById('btn-refresh-all-models');
            const linkBtn = document.getElementById('btn-refresh-all-models-link');
            if (btn) { btn.disabled = true; btn.innerHTML = '<span>⏳ Aggiornamento in corso...</span>'; }
            if (linkBtn) { linkBtn.disabled = true; linkBtn.innerHTML = '<span>⏳ Aggiornamento...</span>'; }

            try {
                const res = await fetch('/api/settings/models/refresh', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: 'all' })
                });
                if (!res.ok) {
                    alert(await extractApiError(res, 'Errore aggiornamento cataloghi'));
                    return;
                }
                const data = await res.json();
                if (data.status === 'success') {
                    const currentProv = document.getElementById('settings-provider-select').value;
                    let summary = `Cataloghi modelli aggiornati con successo per tutti i provider!\n\n`;
                    if (data.results) {
                        for (const [p, r] of Object.entries(data.results)) {
                            summary += `• ${p.toUpperCase()}: ${r.status === 'success' ? (r.count + ' modelli disponibili') : (r.message || r.status)}\n`;
                        }
                    }
                    alert(summary);
                    await loadSettings(currentProv);
                } else {
                    alert(`Errore aggiornamento: ${data.message || 'Errore imprevisto'}`);
                }
            } catch (e) {
                alert('Errore chiamata API: ' + e);
            } finally {
                if (btn) { btn.disabled = false; btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('refresh', 'w-3.5 h-3.5')} Aggiorna Tutti i Provider</span>`; }
                if (linkBtn) { linkBtn.disabled = false; linkBtn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('globe', 'w-3.5 h-3.5')} Aggiorna Tutti</span>`; }
            }
        }

        async function promptCustomModel() {
            const prov = document.getElementById('settings-provider-select').value;
            const modelName = prompt(`Inserisci il nome del nuovo modello per ${prov.toUpperCase()} (es. gpt-4.5-preview, o3-pro, qwen2.5:14b):`);
            if (!modelName || !modelName.trim()) return;

            try {
                const res = await fetch('/api/settings/models', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: prov, model_name: modelName.trim() })
                });
                const data = await res.json();
                if (data.status === 'success') {
                    await loadSettings(prov);
                    document.getElementById('settings-model-select').value = modelName.trim();
                }
            } catch (e) {
                alert('Errore aggiunta modello: ' + e);
            }
        }

        async function testActiveConnection() {
            const prov = document.getElementById('settings-provider-select').value;
            const model = document.getElementById('settings-model-select').value;
            const box = document.getElementById('test-result-box');
            const btn = document.getElementById('btn-test-active');

            box.classList.remove('hidden');
            box.className = 'p-3 rounded-xl border border-indigo-500/40 bg-indigo-500/10 text-indigo-300 text-xs flex items-center gap-2';
            box.innerHTML = `<div class="flex items-center gap-2"><span class="animate-spin">${svgIcon('refresh', 'w-3.5 h-3.5 text-amber-400')}</span><span>Invio richiesta di test al modello <strong>${escapeHtml(prov)}/${escapeHtml(model)}</strong>...</span></div>`;
            btn.disabled = true;

            try {
                const res = await fetch('/api/settings/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ provider: prov, model: model })
                });
                const data = await res.json();
                if (data.status === 'success') {
                    box.className = 'p-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-emerald-300 text-xs';
                    box.innerHTML = `<div class="flex items-start gap-2">${svgIcon('check-circle', 'w-4 h-4 text-emerald-400 shrink-0 mt-0.5')} <div><strong>Connessione Riuscita (${Number(data.elapsed_ms) || 0}ms)!</strong> Risposta: <em>"${escapeHtml(data.response || '')}"</em></div></div>`;
                } else {
                    box.className = 'p-3 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-300 text-xs';
                    box.innerHTML = `<div class="flex items-start gap-2">${svgIcon('x-circle', 'w-4 h-4 text-rose-400 shrink-0 mt-0.5')} <div><strong>Test Fallito:</strong> ${escapeHtml(data.message || '')}</div></div>`;
                }
            } catch (e) {
                box.className = 'p-3 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-300 text-xs';
                box.innerHTML = `<div class="flex items-start gap-2">${svgIcon('x-circle', 'w-4 h-4 text-rose-400 shrink-0 mt-0.5')} <div><strong>Errore di rete:</strong> ${escapeHtml(String(e))}</div></div>`;
            } finally {
                btn.disabled = false;
            }
        }

        function renderApiKeysCards(data) {
            const c = document.getElementById('api-keys-container');
            c.innerHTML = '';

            Object.keys(data.providers).forEach(pKey => {
                const p = data.providers[pKey];
                const card = document.createElement('div');
                card.className = 'glass-panel p-4 rounded-xl border border-cardborder space-y-3';

                const statusBadge = p.is_configured
                    ? `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">● ${tr('key_configured', 'CONFIGURED')}</span>`
                    : `<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-800 text-slate-400 border border-cardborder">○ ${tr('key_missing', 'MISSING')}</span>`;

                const safeKey = escapeHtml(pKey);
                const safeUrl = escapeHtml(p.base_url || '');
                const safeMask = escapeHtml(p.api_key_masked || 'sk-...');
                const safeName = escapeHtml(p.name || pKey);

                let inputsHtml = '';
                if (p.is_local) {
                    inputsHtml = `
                    <div>
                        <label class="block text-[11px] text-slate-400 font-medium mb-1">Base URL Endpoint:</label>
                        <input type="text" id="key-url-${safeKey}" value="${safeUrl}" placeholder="http://localhost:11434/v1"
                               class="w-full bg-[#10141d] border border-cardborder rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none">
                    </div>
                    <div>
                        <label class="block text-[11px] text-slate-400 font-medium mb-1">Cloud API Key (Optional DashScope):</label>
                        <input type="password" id="key-val-${safeKey}" placeholder="${safeMask}"
                               class="w-full bg-[#10141d] border border-cardborder rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none">
                    </div>`;
                } else {
                    inputsHtml = `
                    <div>
                        <label class="block text-[11px] text-slate-400 font-medium mb-1">API Key:</label>
                        <input type="password" id="key-val-${safeKey}" placeholder="${safeMask}"
                               class="w-full bg-[#10141d] border border-cardborder rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none font-mono">
                    </div>
                    <div>
                        <label class="block text-[11px] text-slate-400 font-medium mb-1">Base URL (Custom/Proxy):</label>
                        <input type="text" id="key-url-${safeKey}" value="${safeUrl}"
                               class="w-full bg-[#10141d] border border-cardborder rounded-lg px-2.5 py-1.5 text-xs text-slate-300 focus:outline-none">
                    </div>`;
                }

                card.innerHTML = `
                    <div class="flex items-center justify-between border-b border-cardborder pb-2">
                        <span class="font-bold text-sm text-white">${safeName}</span>
                        ${statusBadge}
                    </div>
                    ${inputsHtml}
                `;
                c.appendChild(card);
            });
        }

        async function saveAllApiKeys() {
            if (!currentSettingsData) return;
            const btn = document.getElementById('btn-save-keys');
            btn.disabled = true;
            btn.innerHTML = `<span>${tr('saving_label', 'Saving...')}</span>`;

            const api_keys = {};
            const base_urls = {};

            Object.keys(currentSettingsData.providers).forEach(pKey => {
                const keyInput = document.getElementById(`key-val-${pKey}`);
                const urlInput = document.getElementById(`key-url-${pKey}`);
                if (keyInput && keyInput.value.trim() && !keyInput.value.includes('••••')) {
                    api_keys[pKey] = keyInput.value.trim();
                }
                if (urlInput && urlInput.value.trim()) {
                    base_urls[pKey] = urlInput.value.trim();
                }
            });

            try {
                const res = await fetch('/api/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ api_keys, base_urls })
                });
                const data = await res.json();
                if (data.status === 'success') {
                    alert(tr('credentials_saved', 'Credentials saved!'));
                    await loadSettings();
                }
            } catch (e) {
                alert('Error saving credentials: ' + e);
            } finally {
                btn.disabled = false;
                btn.innerHTML = `<span class="flex items-center gap-1.5">${svgIcon('save', 'w-3.5 h-3.5')} <span data-i18n="settings_save_keys_btn">${tr('settings_save_keys_btn', 'Save All Credentials')}</span></span>`;
            }
        }

