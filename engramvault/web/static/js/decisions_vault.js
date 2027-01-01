        window.cachedDecisions = [];
        window.currentDecisionsOffset = 0;
        window.DECISIONS_PAGE_SIZE = 50;
        window.decisionsSearchTimer = null;

        function debounceDecisionsSearch() {
            clearTimeout(window.decisionsSearchTimer);
            const q = (document.getElementById('decisions-search-input')?.value || '').trim();
            const clearBtn = document.getElementById('decisions-search-clear');
            if (clearBtn) {
                if (q) clearBtn.classList.remove('hidden');
                else clearBtn.classList.add('hidden');
            }
            window.decisionsSearchTimer = setTimeout(() => {
                loadDecisions(true);
                loadTimeline();
            }, 300);
        }

        function clearDecisionsSearch() {
            const input = document.getElementById('decisions-search-input');
            if (input) input.value = '';
            const clearBtn = document.getElementById('decisions-search-clear');
            if (clearBtn) clearBtn.classList.add('hidden');
            loadDecisions(true);
            loadTimeline();
        }

        async function loadDecisions(reset = true) {
            if (reset) {
                window.currentDecisionsOffset = 0;
                window.cachedDecisions = [];
            }
            const status = document.getElementById('decisions-status-filter')?.value || '';
            const q = (document.getElementById('decisions-search-input')?.value || '').trim();

            let url = `/api/decisions?limit=${window.DECISIONS_PAGE_SIZE}&offset=${window.currentDecisionsOffset}`;
            if (status) url += `&status=${encodeURIComponent(status)}`;
            if (q) url += `&q=${encodeURIComponent(q)}`;

            try {
                const res = await fetch(url);
                const data = await res.json();
                const items = Array.isArray(data) ? data : [];
                if (reset) {
                    window.cachedDecisions = items;
                } else {
                    window.cachedDecisions = window.cachedDecisions.concat(items);
                }

                const loadMoreContainer = document.getElementById('decisions-load-more-container');
                if (loadMoreContainer) {
                    if (items.length === window.DECISIONS_PAGE_SIZE) {
                        loadMoreContainer.classList.remove('hidden');
                    } else {
                        loadMoreContainer.classList.add('hidden');
                    }
                }

                renderDecisionsList(window.cachedDecisions);
            } catch (err) {
                console.error('Failed to load decisions:', err);
            }
        }

        async function loadMoreDecisions() {
            window.currentDecisionsOffset += window.DECISIONS_PAGE_SIZE;
            await loadDecisions(false);
        }

        function renderDecisionsList(listData) {
            const c = document.getElementById('decisions-list');
            if (!c) return;
            c.innerHTML = '';
            const badge = document.getElementById('decisions-count-badge');
            if (badge) badge.innerText = `${listData.length} ${tr('total_label', 'total')}`;
            if (listData.length === 0) {
                c.innerHTML = `<p class="text-xs text-slate-500">${tr('no_decisions', 'No decisions recorded.')}</p>`;
                return;
            }

            listData.forEach(d => {
                const item = document.createElement('div');
                item.className = 'p-3.5 bg-[#10141d] rounded-xl border border-cardborder text-xs space-y-2';
                item.innerHTML = `
                    <div class="flex items-center justify-between">
                        <span class="font-bold text-amber-300 text-sm">${escapeHtml(d.topic)}</span>
                        <div class="flex items-center gap-2">
                            <select data-action="update-dec-status" data-id="${escapeHtml(d.id)}" class="badge-decision px-2 py-0.5 rounded text-[10px] font-mono bg-transparent cursor-pointer">
                                <option value="ADOPTED" ${d.status === 'ADOPTED' ? 'selected' : ''}>ADOPTED</option>
                                <option value="EVALUATING" ${d.status === 'EVALUATING' ? 'selected' : ''}>EVALUATING</option>
                                <option value="ABANDONED" ${d.status === 'ABANDONED' ? 'selected' : ''}>ABANDONED</option>
                            </select>
                            <button type="button" data-action="delete-decision" data-id="${escapeHtml(d.id)}" title="Delete decision" class="text-slate-500 hover:text-rose-400 p-0.5">${svgIcon('x', 'w-3 h-3')}</button>
                        </div>
                    </div>
                    <p class="text-slate-200 leading-relaxed">${escapeHtml(d.decision_text)}</p>
                    <span class="text-xs" style="color:var(--md-on-surface-variant)">${escapeHtml(d.verification_status || "PENDING")}</span>
                    <div class="text-[10px] text-slate-500 flex justify-between pt-1 border-t border-cardborder/40">
                        <span>${tr('source_prefix', 'Source:')} ${d.conversation_title ? escapeHtml(d.conversation_provider + ' - ' + d.conversation_title) : tr('manual_source', 'Manual')}</span>
                        <span>${escapeHtml((d.decided_at || '').slice(0, 10))}</span>
                    </div>
                `;
                c.appendChild(item);
            });
        }

        async function updateDecisionStatus(decId, newStatus) {
            await fetch(`/api/decisions/${decId}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: newStatus })
            });
            loadDecisions(true);
            loadTimeline();
        }

        async function deleteDecision(decId) {
            if (!confirm(tr('confirm_delete_dec', 'Delete this decision?'))) return;
            const res = await fetch(`/api/decisions/${decId}`, { method: 'DELETE' });
            if (res.ok) {
                fetchStats();
                loadDecisions(true);
                loadTimeline();
            }
        }

        function openNewDecisionModal() {
            resetReviewEdit("decision-modal");
            document.getElementById('decision-modal').classList.remove('hidden');
        }

        async function handleCreateDecision(e) {
            e.preventDefault();
            const topic = document.getElementById('new-dec-topic').value.trim();
            const decision_text = document.getElementById('new-dec-text').value.trim();
            const status = document.getElementById('new-dec-status').value;
            const reviewIndex = document.getElementById('decision-form').dataset.reviewIndex;
            if (reviewIndex !== undefined) {
                if (await submitReview('edit', Number(reviewIndex), decision_text)) closeModal('decision-modal');
                return;
            }

            const res = await fetch('/api/decisions', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ topic, decision_text, status })
            });
            if (res.ok) {
                closeModal('decision-modal');
                document.getElementById('decision-form').reset();
                fetchStats();
                loadDecisions(true);
                loadTimeline();
            }
        }

        // --- Timeline ---

        async function loadTimeline() {
            const q = (document.getElementById('decisions-search-input')?.value || '').trim();
            let url = '/api/timeline';
            if (q) url += `?q=${encodeURIComponent(q)}`;

            try {
                const res = await fetch(url);
                const data = await res.json();
                const c = document.getElementById('timeline-list');
                const badge = document.getElementById('timeline-count-badge');
                if (badge) badge.innerText = `${data.length}`;
                if (!c) return;
                c.innerHTML = '';
                if (data.length === 0) {
                    c.innerHTML = `<p class="text-xs text-slate-500">${tr('no_timeline', 'No timeline events found.')}</p>`;
                    return;
                }
                data.forEach(ev => {
                    const div = document.createElement('div');
                    div.className = 'text-xs space-y-0.5 relative group p-1.5 rounded-lg hover:bg-card/40 transition';
                    const dt = (ev.event_date || '').slice(0, 10) || 'N/A';
                    const curr = ev.is_current ? `<span class="text-emerald-400 font-bold">● ${tr('stmt_current', 'CURRENT')}</span>` : `<span class="text-slate-500">○ ${tr('stmt_past', 'PAST')}</span>`;
                    const kindBadge = ev.kind === 'decision' 
                        ? `<span class="text-[9px] px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 font-mono">DECISION</span>` 
                        : `<span class="text-[9px] px-1.5 py-0.5 rounded bg-indigo-500/20 text-indigo-300 font-mono">${escapeHtml(ev.statement_type || "CLAIM")}</span>`;
                    const delAction = ev.kind === 'decision' ? 'delete-decision' : 'delete-stmt';

                    div.innerHTML = `
                        <div class="flex items-center justify-between">
                            <div class="flex items-center gap-2">
                                <span class="text-[10px] font-mono text-indigo-400">${escapeHtml(dt)}</span>
                                ${kindBadge}
                                <span>${escapeHtml(ev.verification_status || "PENDING")}</span>
                                ${curr}
                            </div>
                            <button type="button" data-action="${delAction}" data-id="${escapeHtml(ev.id)}" title="Delete event" class="text-slate-500 hover:text-rose-400 opacity-0 group-hover:opacity-100 transition p-0.5">${svgIcon('x', 'w-3 h-3')}</button>
                        </div>
                        <div class="font-semibold text-white">${escapeHtml(ev.subject)} <span class="text-slate-400 font-normal">(${escapeHtml(ev.predicate)})</span></div>
                        <div class="text-slate-300 italic">"${escapeHtml(ev.object)}"</div>
                    `;
                    c.appendChild(div);
                });
            } catch (err) {
                console.error('Failed to load timeline:', err);
            }
        }

        document.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-action="delete-decision"]') : null;
            if (btn) deleteDecision(btn.dataset.id);
        });

        document.addEventListener('change', (ev) => {
            const sel = ev.target && ev.target.closest ? ev.target.closest('select[data-action="update-dec-status"]') : null;
            if (sel) updateDecisionStatus(sel.dataset.id, sel.value);
        });

        window.cachedVaultConversations = [];
        window.activeVaultConvId = null;
        window.currentVaultOffset = 0;
        window.VAULT_PAGE_SIZE = 50;
        window.vaultSearchTimer = null;

        function debounceVaultSearch() {
            clearTimeout(window.vaultSearchTimer);
            const q = (document.getElementById('vault-search-input')?.value || '').trim();
            const clearBtn = document.getElementById('vault-search-clear');
            if (clearBtn) {
                if (q) clearBtn.classList.remove('hidden');
                else clearBtn.classList.add('hidden');
            }
            window.vaultSearchTimer = setTimeout(() => {
                loadVault(true);
            }, 300);
        }

        function clearVaultSearch() {
            const input = document.getElementById('vault-search-input');
            if (input) input.value = '';
            const clearBtn = document.getElementById('vault-search-clear');
            if (clearBtn) clearBtn.classList.add('hidden');
            loadVault(true);
        }

        async function loadVault(reset = true) {
            if (reset) {
                window.currentVaultOffset = 0;
                document.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-action="delete-decision"]') : null;
            if (btn) deleteDecision(btn.dataset.id);
        });

        document.addEventListener('change', (ev) => {
            const sel = ev.target && ev.target.closest ? ev.target.closest('select[data-action="update-dec-status"]') : null;
            if (sel) updateDecisionStatus(sel.dataset.id, sel.value);
        });

        window.cachedVaultConversations = [];
            }
            const prov = document.getElementById('vault-provider-filter')?.value || '';
            const q = (document.getElementById('vault-search-input')?.value || '').trim();

            let url = `/api/conversations?limit=${window.VAULT_PAGE_SIZE}&offset=${window.currentVaultOffset}`;
            if (prov) url += `&provider=${encodeURIComponent(prov)}`;
            if (q) url += `&q=${encodeURIComponent(q)}`;

            try {
                const res = await fetch(url);
                const data = await res.json();
                const items = Array.isArray(data) ? data : [];
                if (reset) {
                    window.cachedVaultConversations = items;
                } else {
                    window.cachedVaultConversations = window.cachedVaultConversations.concat(items);
                }

                const loadMoreContainer = document.getElementById('vault-load-more-container');
                if (loadMoreContainer) {
                    if (items.length === window.VAULT_PAGE_SIZE) {
                        loadMoreContainer.classList.remove('hidden');
                    } else {
                        loadMoreContainer.classList.add('hidden');
                    }
                }

                renderVaultMasterList(window.cachedVaultConversations);
                if (window.cachedVaultConversations.length > 0) {
                    const targetId = window.activeVaultConvId && window.cachedVaultConversations.some(x => x.id === window.activeVaultConvId)
                        ? window.activeVaultConvId
                        : window.cachedVaultConversations[0].id;
                    selectVaultConversation(targetId);
                } else {
                    window.activeVaultConvId = null;
                    const titleEl = document.getElementById('vault-detail-title');
                    const metaEl = document.getElementById('vault-detail-meta');
                    const mBox = document.getElementById('vault-detail-messages');
                    if (titleEl) titleEl.innerText = tr('vault_no_results', 'No conversations found');
                    if (metaEl) metaEl.innerText = '—';
                    if (mBox) mBox.innerHTML = `<p class="text-slate-500 text-xs">${tr('vault_no_results', 'No conversations matching search criteria.')}</p>`;
                    document.getElementById('vault-delete-btn')?.classList.add('hidden');
                }
            } catch (err) {
                console.error('Failed to load vault conversations:', err);
            }
        }

        async function loadMoreVault() {
            window.currentVaultOffset += window.VAULT_PAGE_SIZE;
            await loadVault(false);
        }

        function renderVaultMasterList(listData) {
            const c = document.getElementById('vault-list');
            if (!c) return;
            c.innerHTML = '';
            listData.forEach(cv => {
                const isSelected = cv.id === window.activeVaultConvId;
                const item = document.createElement('div');
                item.id = `vault-row-${cv.id}`;
                item.className = `glass-panel p-3.5 rounded-xl flex items-center justify-between cursor-pointer transition ${isSelected ? 'border-emerald-500 bg-emerald-500/10' : 'hover:border-emerald-500/40'}`;
                item.onclick = () => selectVaultConversation(cv.id);
                item.innerHTML = `
                    <div class="space-y-1 min-w-0 pr-2">
                        <div class="flex items-center gap-2">
                            <span class="text-[10px] px-2 py-0.5 rounded bg-slate-800 text-slate-300 uppercase font-mono font-bold shrink-0">${escapeHtml(cv.provider)}</span>
                            <span class="font-bold text-white text-xs truncate">${escapeHtml(cv.title)}</span>
                        </div>
                        <p class="text-[11px] text-slate-500 truncate">${escapeHtml((cv.created_at || '').slice(0, 10))} • Ref: ${escapeHtml(cv.external_ref)}</p>
                    </div>
                    <span class="text-emerald-400 shrink-0">${svgIcon('arrow-right', 'w-3 h-3')}</span>
                `;
                c.appendChild(item);
            });
        }

        async function selectVaultConversation(convId) {
            window.activeVaultConvId = convId;
            renderVaultMasterList(window.cachedVaultConversations);
            const res = await fetch(`/api/conversations/${convId}`);
            if (!res.ok) return;
            const data = await res.json();
            const titleEl = document.getElementById('vault-detail-title');
            const metaEl = document.getElementById('vault-detail-meta');
            const mBox = document.getElementById('vault-detail-messages');
            const delBtn = document.getElementById('vault-delete-btn');
            if (delBtn) delBtn.classList.remove('hidden');
            if (titleEl) titleEl.innerText = data.title || 'Conversation';
            if (metaEl) metaEl.innerText = `${(data.provider || '').toUpperCase()} • ${data.created_at || ''} • ${(data.messages || []).length} messages`;
            if (mBox) {
                mBox.innerHTML = '';
                (data.messages || []).forEach(m => {
                    const d = document.createElement('div');
                    const isUser = m.role === 'user';
                    d.className = `p-3.5 rounded-xl text-xs space-y-1.5 ${isUser ? 'bg-emerald-950/30 border border-emerald-500/25 mr-6' : 'bg-[#10141d] border border-cardborder ml-6'}`;
                    d.innerHTML = `
                        <div class="flex justify-between font-bold ${isUser ? 'text-emerald-400' : 'text-indigo-400'}">
                            <span class="flex items-center gap-1.5">${isUser ? svgIcon('user', 'w-3.5 h-3.5 text-slate-400') + ' ' + tr('user_you', 'You') : svgIcon('bot', 'w-3.5 h-3.5 text-emerald-400') + ' ' + escapeHtml((data.provider || '').toUpperCase())}</span>
                            <span class="text-[10px] text-slate-500 font-normal">${escapeHtml((m.ts || '').slice(0, 19).replace('T', ' '))}</span>
                        </div>
                        <div class="text-slate-200 leading-relaxed whitespace-pre-wrap">${escapeHtml(m.content)}</div>
                    `;
                    mBox.appendChild(d);
                });
            }
        }

        async function deleteCurrentVaultConversation() {
            if (!window.activeVaultConvId) return;
            const conv = window.cachedVaultConversations.find(c => c.id === window.activeVaultConvId);
            const title = conv?.title || window.activeVaultConvId;
            const confirmMsg = tr('vault_confirm_delete', `Are you sure you want to permanently delete "${title}" from the Vault?\nAll messages and indexing will be removed.`);
            if (!confirm(confirmMsg)) return;

            try {
                const res = await fetch(`/api/conversations/${window.activeVaultConvId}`, {
                    method: 'DELETE'
                });
                if (!res.ok) {
                    const err = await res.json();
                    alert('Error: ' + (err.detail || 'Failed to delete conversation'));
                    return;
                }
                // Remove from cache
                window.cachedVaultConversations = window.cachedVaultConversations.filter(c => c.id !== window.activeVaultConvId);
                const nextId = window.cachedVaultConversations.length > 0 ? window.cachedVaultConversations[0].id : null;
                window.activeVaultConvId = nextId;
                renderVaultMasterList(window.cachedVaultConversations);
                if (nextId) {
                    selectVaultConversation(nextId);
                } else {
                    const titleEl = document.getElementById('vault-detail-title');
                    const metaEl = document.getElementById('vault-detail-meta');
                    const mBox = document.getElementById('vault-detail-messages');
                    if (titleEl) titleEl.innerText = tr('vault_no_results', 'Select a conversation from the list');
                    if (metaEl) metaEl.innerText = '—';
                    if (mBox) mBox.innerHTML = `<p class="text-slate-500 text-xs">${tr('vault_no_results', 'No conversation selected.')}</p>`;
                    document.getElementById('vault-delete-btn')?.classList.add('hidden');
                }
                await fetchStats();
            } catch (err) {
                alert('Request failed: ' + err.message);
            }
        }

