        function getCategoryDisplayName(cat) {
            const key = `cat_${cat}`;
            const localized = tr(key, null);
            if (localized && localized !== key) return localized;
            const fallbackMap = {
                'software': 'Software & Code',
                'project': 'Projects',
                'homelab_infra': 'Homelab & Infra',
                'hardware_pc': 'Hardware',
                'personal_life': 'Personal Life',
                'general': 'General'
            };
            if (fallbackMap[cat]) return fallbackMap[cat];
            return cat.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
        }

        async function loadCategories() {
            try {
                const res = await fetch('/api/categories');
                if (!res.ok) return;
                const cats = await res.json();
                if (!Array.isArray(cats)) return;
                loadedCategories = cats;

                const filterSel = document.getElementById('entity-cat-filter');
                if (filterSel) {
                    const curVal = filterSel.value;
                    let opts = `<option value="" data-i18n="cat_all">${tr('cat_all', 'All categories')}</option>`;
                    cats.forEach(c => {
                        const lbl = getCategoryDisplayName(c);
                        const sel = c === curVal ? 'selected' : '';
                        opts += `<option value="${escapeHtml(c)}" ${sel}>${escapeHtml(lbl)}</option>`;
                    });
                    filterSel.innerHTML = opts;
                }

                const modalSel = document.getElementById('new-stmt-cat');
                if (modalSel) {
                    const curVal = modalSel.value;
                    let opts = '';
                    cats.forEach(c => {
                        const lbl = getCategoryDisplayName(c);
                        const sel = c === curVal ? 'selected' : '';
                        opts += `<option value="${escapeHtml(c)}" ${sel}>${escapeHtml(lbl)}</option>`;
                    });
                    modalSel.innerHTML = opts;
                }
            } catch (e) {
                console.error('Failed to load categories:', e);
            }
        }

        async function loadEntities() {
            if (loadedCategories.length === 0) {
                await loadCategories();
            }
            const cat = document.getElementById('entity-cat-filter').value;
            const url = cat ? `/api/entities?category=${cat}` : '/api/entities';
            const res = await fetch(url);
            const data = await res.json();

            const c = document.getElementById('entities-container');
            c.innerHTML = '';
            if (data.length === 0) {
                c.innerHTML = `<p class="text-xs text-slate-500 col-span-3">${tr('no_entities', 'No extracted entities yet.')}</p>`;
                return;
            }

            data.forEach(e => {
                const card = document.createElement('div');
                card.className = 'glass-panel p-4 rounded-xl border border-cardborder space-y-3';
                let stmtsHtml = '';

                (e.statements || []).forEach(s => {
                    const badgeClass = s.statement_type === 'FACT' && ['USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT'].includes(s.verification_status) ? 'badge-fact hover:bg-emerald-500/30' : 'badge-claim hover:bg-indigo-500/30';
                    const currColor = s.is_current ? 'text-emerald-400' : 'text-slate-500';
                    const currText = s.is_current ? `● ${tr('stmt_current', 'CURRENT')}` : `○ ${tr('stmt_past', 'PAST')}`;

                    let conflictHtml = '';
                    if (s.conflict_json) {
                        try {
                            const cObj = typeof s.conflict_json === 'string' ? JSON.parse(s.conflict_json) : s.conflict_json;
                            if (cObj && cObj.has_conflict) {
                                const badgeType = cObj.conflict_type === 'SUPERSEDES' ? 'bg-cyan-500/20 text-cyan-300 border-cyan-500/30' : 'bg-amber-500/20 text-amber-300 border-amber-500/30';
                                const iconStr = cObj.conflict_type === 'SUPERSEDES' ? '🔄' : '⚠️';
                                conflictHtml = `
                                <div class="mt-1.5 text-[10px] px-2 py-1 rounded border ${badgeType} flex items-center gap-1.5">
                                    <span>${iconStr} <strong>${escapeHtml(cObj.conflict_type || 'CONFLITTO')}:</strong></span>
                                    <span class="truncate" title="${escapeHtml(cObj.explanation || '')}">${escapeHtml(cObj.explanation || cObj.conflicting_summary || '')}</span>
                                </div>`;
                            }
                        } catch(err) {}
                    }
                    
                    stmtsHtml += `
                    <div class="text-xs p-2.5 rounded-lg bg-[#10141d] border border-cardborder/50 group relative">
                        <div class="flex items-center justify-between mb-1.5">
                            <button type="button" data-action="toggle-stmt-type" data-id="${escapeHtml(s.id)}" data-type="${escapeHtml(s.statement_type)}" title="Click to toggle FACT/CLAIM"
                                    class="px-1.5 py-0.5 rounded text-[10px] font-bold uppercase transition cursor-pointer ${badgeClass}">
                                ${escapeHtml(s.statement_type)} · ${escapeHtml(s.verification_status || "PENDING")} ⇄
                            </button>
                            <div class="flex items-center gap-2">
                                <button type="button" data-action="toggle-stmt-status" data-id="${escapeHtml(s.id)}" data-current="${s.is_current ? '1' : '0'}" title="Click to toggle active/past status"
                                        class="${currColor} font-mono text-[10px] hover:underline cursor-pointer">
                                    ${currText}
                                </button>
                                <button type="button" data-action="delete-stmt" data-id="${escapeHtml(s.id)}" title="Delete statement"
                                        class="text-slate-500 hover:text-rose-400 transition p-0.5">
                                    ${svgIcon('x', 'w-3 h-3')}
                                </button>
                            </div>
                        </div>
                        <div class="text-slate-200"><strong>${escapeHtml(s.predicate)}:</strong> ${escapeHtml(s.object)}</div>
                        ${conflictHtml}
                        <div class="text-[10px] text-slate-500 mt-1 flex justify-between">
                            <span>${s.conversation_title ? tr('source_prefix', 'Source:') + ' ' + escapeHtml(s.conversation_title) : escapeHtml(s.notes || '')}</span>
                            <span>${escapeHtml((s.valid_from || '').slice(0, 10))}</span>
                        </div>
                    </div>`;
                });

                card.innerHTML = `
                    <div class="flex items-center justify-between">
                        <h4 class="font-bold text-white text-sm flex items-center gap-1.5">
                            <span>${escapeHtml(e.name)}</span>
                        </h4>
                        <div class="flex items-center gap-1">
                            <span class="text-[10px] px-2 py-0.5 rounded bg-slate-800 text-slate-400 uppercase font-mono">${escapeHtml(e.category)}</span>
                            <button type="button" data-action="delete-entity" data-id="${escapeHtml(e.id)}" data-name="${escapeHtml(e.name)}" title="Delete entity" class="text-slate-500 hover:text-rose-400 p-0.5">${svgIcon('x', 'w-3 h-3')}</button>
                        </div>
                    </div>
                    <div class="space-y-2">${stmtsHtml || `<span class="text-xs text-slate-500">${tr('no_statements', 'No statements recorded')}</span>`}</div>
                `;
                c.appendChild(card);
            });
        }

        async function toggleStatementType(stmtId, currentType) {
            const newType = currentType === 'FACT' ? 'CLAIM' : 'FACT';
            const res = await fetch(`/api/statements/${stmtId}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ statement_type: newType })
            });
            if (res.ok) {
                fetchStats();
                loadEntities();
            }
        }

        async function toggleStatementStatus(stmtId, currentStatus) {
            const newStatus = currentStatus ? 0 : 1;
            const res = await fetch(`/api/statements/${stmtId}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_current: newStatus })
            });
            if (res.ok) {
                loadEntities();
            }
        }

        async function deleteStatement(stmtId) {
            if (!confirm(tr('confirm_delete_stmt', 'Delete this fact/claim?'))) return;
            const res = await fetch(`/api/statements/${stmtId}`, { method: 'DELETE' });
            if (res.ok) {
                fetchStats();
                loadEntities();
                loadTimeline();
            }
        }

        async function deleteEntity(entityId, name) {
            if (!confirm(`${tr('confirm_delete_entity', 'Delete entity')} "${name}"?`)) return;
            const res = await fetch(`/api/entities/${entityId}`, { method: 'DELETE' });
            if (res.ok) {
                fetchStats();
                loadEntities();
            }
        }

        function openNewStatementModal() {
            resetReviewEdit("statement-modal");
            loadCategories();
            document.getElementById('statement-modal').classList.remove('hidden');
        }

        async function handleCreateStatement(e) {
            e.preventDefault();
            const subject = document.getElementById('new-stmt-subject').value.trim();
            const predicate = document.getElementById('new-stmt-predicate').value.trim();
            const object = document.getElementById('new-stmt-object').value.trim();
            const statement_type = document.getElementById('new-stmt-type').value;
            const entity_category = document.getElementById('new-stmt-cat').value;
            const reviewIndex = document.getElementById('statement-form').dataset.reviewIndex;
            if (reviewIndex !== undefined) {
                if (await submitReview('edit', Number(reviewIndex), object)) closeModal('statement-modal');
                return;
            }

            const res = await fetch('/api/statements', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ subject, predicate, object, statement_type, entity_category })
            });
            if (res.ok) {
                closeModal('statement-modal');
                document.getElementById('statement-form').reset();
                fetchStats();
                loadEntities();
            }
        }

        let currentKnowledgeView = 'entities';
        let activeReviewFilter = 'all';

        function switchKnowledgeView(view) {
            currentKnowledgeView = view;
            const btnEntities = document.getElementById('btn-view-entities');
            const btnRelations = document.getElementById('btn-view-relations');
            const btnReview = document.getElementById('btn-view-review');
            const btnBlocks = document.getElementById('btn-view-blocks');
            const entContainer = document.getElementById('entities-container');
            const relContainer = document.getElementById('relations-container');
            const revContainer = document.getElementById('review-queue-container');
            const blkContainer = document.getElementById('memory-blocks-container');
            const btnAddFact = document.getElementById('btn-add-fact');
            const btnAddRel = document.getElementById('btn-add-relation');
            const btnAddBlk = document.getElementById('btn-add-block');
            const catFilter = document.getElementById('entity-cat-filter');

            const inactiveCls = 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-800 text-slate-400 border border-transparent hover:text-white transition flex items-center gap-1.5';
            if (btnEntities) btnEntities.className = inactiveCls;
            if (btnRelations) btnRelations.className = inactiveCls;
            if (btnReview) btnReview.className = inactiveCls;
            if (btnBlocks) btnBlocks.className = inactiveCls;
            if (entContainer) entContainer.classList.add('hidden');
            if (relContainer) relContainer.classList.add('hidden');
            if (revContainer) revContainer.classList.add('hidden');
            if (blkContainer) blkContainer.classList.add('hidden');
            if (btnAddFact) btnAddFact.classList.add('hidden');
            if (btnAddRel) btnAddRel.classList.add('hidden');
            if (btnAddBlk) btnAddBlk.classList.add('hidden');
            if (catFilter) catFilter.classList.add('hidden');

            if (view === 'relations') {
                if (btnRelations) btnRelations.className = 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-indigo-600/30 text-indigo-400 border border-indigo-500/30 transition flex items-center gap-1.5';
                if (relContainer) relContainer.classList.remove('hidden');
                if (btnAddRel) btnAddRel.classList.remove('hidden');
                loadRelations();
            } else if (view === 'review') {
                if (btnReview) btnReview.className = 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-amber-600/30 text-amber-300 border border-amber-500/30 transition flex items-center gap-1.5';
                if (revContainer) revContainer.classList.remove('hidden');
                loadReviewQueue(activeReviewFilter);
            } else if (view === 'blocks') {
                if (btnBlocks) btnBlocks.className = 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-teal-600/30 text-teal-300 border border-teal-500/30 transition flex items-center gap-1.5';
                if (blkContainer) blkContainer.classList.remove('hidden');
                if (btnAddBlk) btnAddBlk.classList.remove('hidden');
                loadMemoryBlocks();
            } else {
                if (btnEntities) btnEntities.className = 'px-2.5 py-1 rounded-lg text-xs font-semibold bg-emerald-600/30 text-emerald-400 border border-emerald-500/30 transition flex items-center gap-1.5';
                if (entContainer) entContainer.classList.remove('hidden');
                if (btnAddFact) btnAddFact.classList.remove('hidden');
                if (catFilter) catFilter.classList.remove('hidden');
                loadEntities();
            }
        }

        let loadedMemoryBlocks = [];

        async function loadMemoryBlocks() {
            const c = document.getElementById('memory-blocks-container');
            if (!c) return;
            try {
                const res = await fetch('/api/memory-blocks?include_inactive=true');
                if (!res.ok) return;
                loadedMemoryBlocks = await res.json();
                c.innerHTML = '';
                if (!loadedMemoryBlocks.length) {
                    c.innerHTML = `<p class="text-xs text-slate-500 col-span-2">${tr('no_memory_blocks', 'No Core Memory Blocks yet. Click + New Block to create one.')}</p>`;
                    return;
                }
                loadedMemoryBlocks.forEach(b => {
                    const ratio = b.max_chars > 0 ? b.used_chars / b.max_chars : 0;
                    const barColor = ratio >= 0.9 ? 'text-rose-400' : (ratio >= 0.75 ? 'text-amber-400' : 'text-emerald-400');
                    const catLabel = b.category ? escapeHtml(b.category) : 'global';
                    const card = document.createElement('div');
                    card.className = `glass-panel p-4 rounded-xl border ${b.is_active ? 'border-cardborder' : 'border-slate-700/40 opacity-60'} space-y-2`;
                    card.innerHTML = `
                        <div class="flex items-start justify-between gap-2">
                            <div>
                                <div class="text-sm font-bold text-white">${escapeHtml(b.title)}</div>
                                <div class="text-[11px] text-slate-400 font-mono">${escapeHtml(b.label)} · ${catLabel}</div>
                            </div>
                            <span class="text-[11px] font-mono ${barColor}">${b.used_chars}/${b.max_chars}</span>
                        </div>
                        <pre class="text-xs text-slate-300 bg-[#10141d] border border-cardborder rounded-lg p-2.5 whitespace-pre-wrap max-h-40 overflow-y-auto">${escapeHtml(b.content || '')}</pre>
                        <div class="flex items-center justify-end gap-2 pt-1 text-xs">
                            <button type="button" data-action="edit-block" data-label="${escapeHtml(b.label)}" class="px-2.5 py-1 rounded bg-slate-800 text-slate-200 hover:text-white">${tr('btn_edit', 'Edit')}</button>
                            <button type="button" data-action="toggle-block" data-label="${escapeHtml(b.label)}" data-next-active="${!b.is_active ? '1' : '0'}" class="px-2.5 py-1 rounded bg-slate-800 text-slate-200 hover:text-white">${b.is_active ? tr('btn_disable', 'Disable') : tr('btn_enable', 'Enable')}</button>
                            <button type="button" data-action="delete-block" data-label="${escapeHtml(b.label)}" class="px-2.5 py-1 rounded bg-rose-900/40 text-rose-300 hover:bg-rose-800/60">${tr('btn_delete', 'Delete')}</button>
                        </div>
                    `;
                    c.appendChild(card);
                });
            } catch (e) {
                console.error('Failed to load memory blocks:', e);
            }
        }

        function updateBlockCharCounter() {
            const contentEl = document.getElementById('block-content');
            const maxEl = document.getElementById('block-max-chars');
            const counter = document.getElementById('block-char-counter');
            if (!contentEl || !maxEl || !counter) return;
            const used = contentEl.value.length;
            const max = Math.max(100, parseInt(maxEl.value || '2000', 10));
            counter.textContent = `${used} / ${max}`;
            counter.className = used > max
                ? 'text-[11px] font-mono text-rose-400 font-bold'
                : (used / max >= 0.8 ? 'text-[11px] font-mono text-amber-400' : 'text-[11px] font-mono text-emerald-400');
        }

        function openMemoryBlockModal(editLabel = null) {
            const modal = document.getElementById('memory-block-modal');
            const modeEl = document.getElementById('block-edit-mode');
            const labelEl = document.getElementById('block-label');
            const titleEl = document.getElementById('block-title');
            const catEl = document.getElementById('block-category');
            const maxEl = document.getElementById('block-max-chars');
            const contentEl = document.getElementById('block-content');
            if (!modal) return;
            const existing = editLabel ? loadedMemoryBlocks.find(b => b.label === editLabel) : null;
            if (existing) {
                modeEl.value = 'edit';
                labelEl.value = existing.label;
                labelEl.disabled = true;
                titleEl.value = existing.title;
                catEl.value = existing.category || '';
                maxEl.value = existing.max_chars;
                contentEl.value = existing.content || '';
            } else {
                modeEl.value = 'create';
                labelEl.value = '';
                labelEl.disabled = false;
                titleEl.value = '';
                catEl.value = '';
                maxEl.value = 2000;
                contentEl.value = '';
            }
            updateBlockCharCounter();
            modal.classList.remove('hidden');
        }

        async function handleSaveMemoryBlock(ev) {
            ev.preventDefault();
            const mode = document.getElementById('block-edit-mode').value;
            const label = document.getElementById('block-label').value.trim();
            const payload = {
                title: document.getElementById('block-title').value.trim(),
                category: document.getElementById('block-category').value.trim() || null,
                max_chars: parseInt(document.getElementById('block-max-chars').value || '2000', 10),
                content: document.getElementById('block-content').value,
            };
            const url = mode === 'edit' ? `/api/memory-blocks/${encodeURIComponent(label)}` : '/api/memory-blocks';
            const method = mode === 'edit' ? 'PATCH' : 'POST';
            if (mode === 'create') payload.label = label;
            const res = await fetch(url, {
                method,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                alert(typeof err.detail === 'object' ? (err.detail.message || 'Budget exceeded') : (err.detail || 'Save failed'));
                return;
            }
            closeModal('memory-block-modal');
            loadMemoryBlocks();
        }

        async function toggleMemoryBlockActive(label, nextActive) {
            await fetch(`/api/memory-blocks/${encodeURIComponent(label)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_active: nextActive }),
            });
            loadMemoryBlocks();
        }

        async function deleteMemoryBlock(label) {
            if (!confirm(`Delete memory block '${label}'?`)) return;
            await fetch(`/api/memory-blocks/${encodeURIComponent(label)}`, { method: 'DELETE' });
            loadMemoryBlocks();
        }

        let reviewItems = [];
        let reviewOffset = 0;
        let reviewRequest = 0;
        let reviewSearchQuery = '';
        let reviewIncludeClaims = false;
        let reviewAuthorFilter = '';
        let reviewSearchTimer = null;

        function onReviewSearchInput(value) {
            reviewSearchQuery = value || '';
            if (reviewSearchTimer) clearTimeout(reviewSearchTimer);
            reviewSearchTimer = setTimeout(() => loadReviewQueue(activeReviewFilter, 0), 220);
        }

        function onReviewToggleClaims(checked) {
            reviewIncludeClaims = Boolean(checked);
            loadReviewQueue(activeReviewFilter, 0);
        }

        function onReviewAuthorChange(value) {
            reviewAuthorFilter = value || '';
            loadReviewQueue(activeReviewFilter, 0);
        }

        function formatReadableFact(subject, predicate, obj) {
            const s = String(subject || '').trim();
            const p = String(predicate || '').trim().toLowerCase().replace(/[\s-]+/g, '_');
            const o = String(obj || '').trim();
            const isIt = (typeof currentLang !== 'undefined' && currentLang === 'it');
            const isUserSubj = ['utente', 'user', 'io', 'me'].includes(s.toLowerCase());
            const oLow = o.toLowerCase();
            if (p === 'owned_by_user' || p === 'owns') {
                if (['true', '1', 'yes', 'si', 'sì', 'posseduto', 'presente'].includes(oLow)) {
                    return isIt ? `Possiedi ${s}` : `You own ${s}`;
                }
                if (['false', '0', 'no', 'venduto', 'dismesso', 'assente'].includes(oLow)) {
                    return isIt ? `Non possiedi più ${s}` : `You no longer own ${s}`;
                }
                return isUserSubj ? (isIt ? `Possiedi ${o}` : `You own ${o}`) : (isIt ? `${s} possiede ${o}` : `${s} owns ${o}`);
            }
            if (p === 'uses' || p === 'runs_software') {
                return isUserSubj ? (isIt ? `Usi ${o}` : `You use ${o}`) : (isIt ? `${s} usa ${o}` : `${s} uses ${o}`);
            }
            if (p === 'runs_os' || p === 'os' || p === 'operating_system') {
                return isIt ? `${s} usa come sistema operativo ${o}` : `${s} runs ${o}`;
            }
            if (p === 'primary_db' || p === 'main_db' || p === 'database' || p === 'default_database') {
                return isIt ? `${s} usa come database principale ${o}` : `${s} uses ${o} as primary database`;
            }
            if (p === 'deployed_at' || p === 'hosted_at' || p === 'hosted_on' || p === 'runs_on') {
                return isIt ? `${s} gira su ${o}` : `${s} is hosted on ${o}`;
            }
            if (p === 'points_to') {
                return isIt ? `${s} punta a ${o}` : `${s} points to ${o}`;
            }
            if (p === 'assigned_ip' || p === 'ip_address') {
                return isIt ? `${s} ha indirizzo IP ${o}` : `${s} has IP address ${o}`;
            }
            if (p === 'preference' || p === 'prefers') {
                return isUserSubj ? (isIt ? `Preferisci: ${o}` : `You prefer: ${o}`) : (isIt ? `Preferenza (${s}): ${o}` : `Preference (${s}): ${o}`);
            }
            return `${s} · ${predicate} → ${o}`;
        }

        async function resolveConflictChoice(index, choice) {
            const item = reviewItems[index];
            if (!item) return;
            const ctx = item.conflict_context || {};
            const feedback = document.getElementById('review-feedback');
            try {
                const res = await fetch('/api/curation/review/resolve-conflict', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        statement_id: item.id,
                        conflicting_id: ctx.existing ? ctx.existing.id : null,
                        choice,
                    }),
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || tr('review_error', 'Could not complete the review request'));
                if (feedback) feedback.textContent = tr('review_saved', 'Review saved');
                await loadReviewQueue(activeReviewFilter, reviewOffset);
                loadStats();
            } catch (error) {
                if (feedback) feedback.textContent = error.message || tr('review_error', 'Could not complete the review request');
            }
        }

        async function loadReviewQueue(filterType = 'all', offset = 0) {
            activeReviewFilter = filterType || 'all';
            reviewOffset = Math.max(0, offset);
            const request = ++reviewRequest;
            const c = document.getElementById('review-queue-container');
            if (!c) return;
            const hadSearchFocus = document.activeElement && document.activeElement.id === 'review-search-input';
            const selStart = hadSearchFocus ? document.activeElement.selectionStart : null;
            try {
                const params = new URLSearchParams({item_type: activeReviewFilter, limit: 50, offset: reviewOffset});
                if (reviewSearchQuery.trim()) params.set('q', reviewSearchQuery.trim());
                if (reviewIncludeClaims) params.set('include_assistant_claims', 'true');
                if (reviewAuthorFilter) params.set('author', reviewAuthorFilter);
                const res = await fetch(`/api/curation/review-queue?${params}`);
                if (!res.ok) throw new Error(String(res.status));
                const data = await res.json();
                if (request !== reviewRequest) return;
                const counts = data.counts || {};
                const badge = document.getElementById('review-queue-badge');
                const pending = counts.pending_verification || 0;
                if (badge && !reviewSearchQuery.trim() && !reviewIncludeClaims && !reviewAuthorFilter) {
                    badge.textContent = String(pending);
                    badge.classList.toggle('hidden', !pending);
                }
                const filters = [
                    ['all', 'review_all', counts.total],
                    ['pending_verification', 'review_pending', pending],
                    ['conflict', 'review_conflicts', counts.conflicts],
                    ['low_confidence', 'review_low', counts.low_confidence],
                    ['stale_decision', 'review_decisions', counts.stale_decisions]
                ];
                reviewItems = data.items || [];
                const filterBar = filters.map(([key, label, count]) => `<button type="button" class="btn ${activeReviewFilter === key ? 'btn-primary' : 'btn-outlined'}" data-click="loadReviewQueue" data-arg="${escapeHtml(key)}">${escapeHtml(tr(label, label))} (${Number(count || 0)})</button>`).join('');
                const authorOptions = [
                    ['', tr('review_author_all', 'All authors')],
                    ['agent', tr('review_author_agent', 'Agents only')],
                    ['user', tr('review_author_user', 'User only')],
                    ['assistant', tr('review_author_assistant', 'Assistant')],
                ].map(([val, lbl]) => `<option value="${val}" ${reviewAuthorFilter === val ? 'selected' : ''}>${escapeHtml(lbl)}</option>`).join('');
                const searchBar = `<div class="flex flex-wrap gap-3 items-center"><input id="review-search-input" type="search" value="${escapeHtml(reviewSearchQuery)}" data-input="onReviewSearchInput" placeholder="${escapeHtml(tr('review_search_placeholder', 'Search subject, value, notes...'))}" class="bg-[#10141d] border border-cardborder rounded-xl px-3 py-1.5 text-xs text-white w-64"><select data-change="onReviewAuthorChange" class="bg-[#10141d] border border-cardborder rounded-xl px-3 py-1.5 text-xs text-white">${authorOptions}</select><label class="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer"><input type="checkbox" ${reviewIncludeClaims ? 'checked' : ''} data-change="onReviewToggleClaims"><span>${escapeHtml(tr('review_include_claims', 'Include assistant claims'))}</span></label></div>`;
                const cards = reviewItems.map((item, index) => renderReviewCard(item, index)).join('');
                const paging = `<div class="flex flex-wrap gap-2 items-center"><button type="button" class="btn btn-outlined" data-click="loadReviewQueue" data-arg="${escapeHtml(activeReviewFilter)}" data-offset="${Math.max(0, reviewOffset - 50)}" ${reviewOffset === 0 ? 'disabled' : ''}>${escapeHtml(tr('review_prev', 'Previous'))}</button><span>${reviewOffset + (reviewItems.length ? 1 : 0)}–${reviewOffset + reviewItems.length} / ${Number(data.filtered_total)}</span><button type="button" class="btn btn-outlined" data-click="loadReviewQueue" data-arg="${escapeHtml(activeReviewFilter)}" data-offset="${reviewOffset + 50}" ${reviewOffset + 50 >= data.filtered_total ? 'disabled' : ''}>${escapeHtml(tr('review_next', 'Next'))}</button></div>`;
                c.innerHTML = `<div class="flex flex-wrap gap-2">${filterBar}</div>${searchBar}<div class="flex flex-wrap gap-2 items-center"><span id="review-selected">0</span><button type="button" class="btn btn-primary" data-click="submitReview" data-arg="confirm">${escapeHtml(tr('review_confirm_selected', 'Confirm selected'))}</button><button type="button" class="btn btn-outlined" data-click="submitReview" data-arg="reject">${escapeHtml(tr('review_reject_selected', 'Reject selected'))}</button></div>${cards || `<p>${escapeHtml(tr('review_empty', 'No items to review'))}</p>`}${paging}<p role="status" id="review-feedback"></p>`;
                if (hadSearchFocus) {
                    const input = document.getElementById('review-search-input');
                    if (input) {
                        input.focus();
                        if (selStart !== null) input.setSelectionRange(selStart, selStart);
                    }
                }
            } catch (error) {
                if (request === reviewRequest) c.textContent = tr('review_error', 'Could not load Review Queue');
            }
        }

        function renderReviewCard(item, index) {
            const meta = item.metadata || {};
            const source = meta.source_conversation_id ? `<button type="button" class="btn btn-outlined" data-click="openReviewSource" data-index="${index}">${escapeHtml(tr('review_source', 'Original evidence'))}</button>` : '';
            const verified = ['USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT'].includes(meta.verification_status);
            const noteText = (meta.notes || '').trim();

            if (item.record_kind === 'statement' && item.item_type === 'conflict') {
                const ctx = item.conflict_context || {};
                const fact1 = formatReadableFact(meta.subject, meta.predicate, meta.object);
                const ex = ctx.existing;
                const fact2 = ex ? formatReadableFact(ex.subject, ex.predicate, ex.object) : (ctx.reason || '');
                const exNote = ex && ex.notes ? `<p class="text-xs italic" style="color:var(--md-on-surface-variant)">${escapeHtml(ex.notes)}</p>` : '';
                const keep2Btn = ex ? `<button type="button" class="btn btn-outlined" data-click="resolveConflictChoice" data-index="${index}" data-arg="keep_existing">${escapeHtml(tr('review_keep_2', 'Keep only Fact 2'))}</button>` : '';
                const keepBothBtn = ctx.allows_keep_both !== false ? `<button type="button" class="btn btn-outlined" data-click="resolveConflictChoice" data-index="${index}" data-arg="keep_both">${escapeHtml(tr('review_keep_both', 'Keep both'))}</button>` : '';
                return `<article class="glass-panel p-4 rounded-xl border border-cardborder flex flex-col gap-2" style="background:var(--md-surface-container);color:var(--md-on-surface)"><label class="flex flex-wrap gap-2 items-center"><input type="checkbox" class="review-checkbox" value="${index}" data-change="updateReviewSelection" aria-label="${escapeHtml(tr('review_select', 'Select item'))}"><span class="text-[10px] font-semibold px-1.5 py-0.5 rounded border border-amber-500/30 bg-amber-500/20 text-amber-300">${escapeHtml(tr('review_q_conflict', 'Possible conflict — What should I do?'))}</span></label><div class="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs"><div class="p-2.5 rounded-lg border border-cardborder"><p class="font-semibold text-emerald-400">${escapeHtml(tr('review_conflict_fact1', 'Fact 1 (new)'))}</p><p class="text-sm font-medium mt-1">${escapeHtml(fact1)}</p>${noteText ? `<p class="text-xs italic mt-1" style="color:var(--md-on-surface-variant)">${escapeHtml(noteText)}</p>` : ''}</div><div class="p-2.5 rounded-lg border border-cardborder"><p class="font-semibold text-amber-400">${escapeHtml(tr('review_conflict_fact2', 'Fact 2 (existing)'))}</p><p class="text-sm font-medium mt-1">${escapeHtml(fact2)}</p>${exNote}</div></div><div class="flex flex-wrap gap-2"><button type="button" class="btn btn-primary" data-click="resolveConflictChoice" data-index="${index}" data-arg="keep_new">${escapeHtml(tr('review_keep_1', 'Keep only Fact 1'))}</button>${keep2Btn}${keepBothBtn}<button type="button" class="btn btn-outlined" data-click="resolveConflictChoice" data-index="${index}" data-arg="reject_both">${escapeHtml(tr('review_reject_both', 'Delete both'))}</button>${source}</div></article>`;
            }

            if (item.record_kind === 'decision') {
                const actions = item.item_type === 'stale_decision' && verified
                    ? `<button type="button" class="btn btn-primary" data-click="updateReviewDecisionAt" data-index="${index}" data-arg="ADOPTED">${escapeHtml(tr('review_adopt', 'Adopt'))}</button><button type="button" class="btn btn-outlined" data-click="updateReviewDecisionAt" data-index="${index}" data-arg="ABANDONED">${escapeHtml(tr('review_abandon', 'Abandon'))}</button>`
                    : `<button type="button" class="btn btn-primary" data-click="submitReview" data-arg="confirm" data-index="${index}">${escapeHtml(tr('review_confirm', 'Confirm'))}</button>${verified ? '' : `<button type="button" class="btn btn-outlined" data-click="editReview" data-index="${index}">${escapeHtml(tr('review_edit', 'Edit'))}</button>`}<button type="button" class="btn btn-outlined" data-click="submitReview" data-arg="reject" data-index="${index}">${escapeHtml(tr('review_no_discard', 'No, discard'))}</button>`;
                return `<article class="glass-panel p-4 rounded-xl border border-cardborder flex flex-col gap-2" style="background:var(--md-surface-container);color:var(--md-on-surface)"><label class="flex flex-wrap gap-2 items-center"><input type="checkbox" class="review-checkbox" value="${index}" data-change="updateReviewSelection" aria-label="${escapeHtml(tr('review_select', 'Select item'))}"><span class="text-[10px] font-semibold px-1.5 py-0.5 rounded border border-cardborder">DECISION</span><strong>${escapeHtml(tr('review_q_decision', 'Confirm this decision?'))}</strong></label><p class="text-sm font-medium">${escapeHtml(item.title || '')}: ${escapeHtml(item.detail || '')}</p><p class="text-xs" style="color:var(--md-on-surface-variant)">${escapeHtml(meta.author || tr('review_unknown_author','Unknown author'))} · ${escapeHtml(meta.status || 'ADOPTED')} · ${escapeHtml(meta.verification_status || 'PENDING')}</p><div class="flex flex-wrap gap-2">${actions}${source}</div></article>`;
            }

            const readable = formatReadableFact(meta.subject, meta.predicate, meta.object);
            const kindLabel = meta.statement_type || 'FACT';
            const actions = `<button type="button" class="btn btn-primary" data-click="submitReview" data-arg="confirm" data-index="${index}">${escapeHtml(tr('review_yes_fact', "Yes, it's a fact"))}</button><button type="button" class="btn btn-outlined" data-click="submitReview" data-arg="reject" data-index="${index}">${escapeHtml(tr('review_no_discard', 'No, discard'))}</button><button type="button" class="btn btn-outlined" data-click="submitReview" data-arg="archive" data-index="${index}">${escapeHtml(tr('review_was_past', 'Was true in the past'))}</button>${verified ? '' : `<button type="button" class="btn btn-outlined" data-click="editReview" data-index="${index}">${escapeHtml(tr('review_edit', 'Edit'))}</button>`}`;
            return `<article class="glass-panel p-4 rounded-xl border border-cardborder flex flex-col gap-2" style="background:var(--md-surface-container);color:var(--md-on-surface)"><label class="flex flex-wrap gap-2 items-center"><input type="checkbox" class="review-checkbox" value="${index}" data-change="updateReviewSelection" aria-label="${escapeHtml(tr('review_select', 'Select item'))}"><span class="text-[10px] font-semibold px-1.5 py-0.5 rounded border border-cardborder">${escapeHtml(kindLabel)}</span><strong>${escapeHtml(tr('review_q_fact', 'Is this a fact?'))}</strong></label><p class="text-sm font-medium">${escapeHtml(readable)}</p>${noteText ? `<p class="text-xs italic" style="color:var(--md-on-surface-variant)">${escapeHtml(noteText)}</p>` : ''}<p class="text-xs" style="color:var(--md-on-surface-variant)">${escapeHtml(item.title || '')} · ${escapeHtml(meta.author || tr('review_unknown_author','Unknown author'))} · ${escapeHtml(meta.verification_status || 'PENDING')}${meta.confidence == null ? '' : ` · ${escapeHtml(String(meta.confidence))}`}</p><div class="flex flex-wrap gap-2">${actions}${source}</div></article>`;
        }

        function updateReviewSelection() {
            document.getElementById('review-selected').textContent = String(document.querySelectorAll('.review-checkbox:checked').length);
        }

        function openReviewSource(index) {
            openModal(reviewItems[index].metadata.source_conversation_id);
        }

        function resetReviewEdit(modalId) {
            const modal = document.getElementById(modalId);
            if (!modal) return;
            const form = modal.querySelector('form');
            if (form.dataset.reviewIndex === undefined) return;
            delete form.dataset.reviewIndex;
            form.reset();
            form.querySelectorAll('input, select, textarea').forEach(el => { el.disabled = false; });
            modal.querySelector('h3').textContent = tr(modalId === 'statement-modal' ? 'modal_stmt_title' : 'modal_dec_title', 'New record');
            form.querySelector('button[type="submit"]').textContent = tr(modalId === 'statement-modal' ? 'btn_save_fact' : 'btn_save_decision', 'Save');
        }

        function editReview(index) {
            const item = reviewItems[index];
            const meta = item.metadata || {};
            const isStatement = item.record_kind === 'statement';
            const modalId = isStatement ? 'statement-modal' : 'decision-modal';
            resetReviewEdit(modalId);
            const modal = document.getElementById(modalId);
            const form = modal.querySelector('form');
            form.dataset.reviewIndex = String(index);
            const valueId = isStatement ? 'new-stmt-object' : 'new-dec-text';
            if (isStatement) {
                document.getElementById('new-stmt-subject').value = meta.subject || '';
                document.getElementById('new-stmt-predicate').value = meta.predicate || '';
                document.getElementById('new-stmt-type').value = meta.statement_type || 'CLAIM';
            } else {
                document.getElementById('new-dec-topic').value = meta.topic || '';
                document.getElementById('new-dec-status').value = meta.status || 'EVALUATING';
            }
            form.querySelectorAll('input, select, textarea').forEach(el => { el.disabled = el.id !== valueId; });
            document.getElementById(valueId).value = item.detail || '';
            modal.querySelector('h3').textContent = tr('review_edit', 'Edit');
            form.querySelector('button[type="submit"]').textContent = tr('review_save_pending', 'Save for review');
            modal.classList.remove('hidden');
            document.getElementById(valueId).focus();
        }

        async function submitReview(action, index = null, value = null) {
            const indexes = index === null ? Array.from(document.querySelectorAll('.review-checkbox:checked'), el => Number(el.value)) : [index];
            const items = indexes.map(i => ({id: reviewItems[i].id, kind: reviewItems[i].record_kind, value}));
            if (!items.length) return false;
            try {
                const res = await fetch('/api/curation/review', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action, items})});
                if (!res.ok) throw new Error(String(res.status));
                const data = await res.json();
                await loadReviewQueue(activeReviewFilter, reviewOffset);
                const failures = (data.items || []).filter(item => !item.success);
                const failed = failures.length;
                const feedback = document.getElementById('review-feedback');
                if (feedback) feedback.textContent = failed ? `${tr('review_partial', 'Some items failed')}: ${failed}. ${failures.map(item => item.error || '').filter(Boolean).join(' · ')}` : tr('review_saved', 'Review saved');
                fetchStats();
                return failed === 0;
            } catch (error) {
                const feedback = document.getElementById('review-feedback');
                if (feedback) feedback.textContent = tr('review_error', 'Review request failed');
                return false;
            }
        }

        async function updateReviewDecisionAt(index, status) {
            const item = reviewItems[index];
            const res = await fetch(`/api/decisions/${encodeURIComponent(item.id)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({status})});
            if (res.ok) await loadReviewQueue(activeReviewFilter, reviewOffset);
        }

        async function loadRelations() {
            const res = await fetch('/api/relations?limit=150');
            const data = await res.json();
            const c = document.getElementById('relations-container');
            if (!c) return;
            c.innerHTML = '';

            if (!data || data.length === 0) {
                c.innerHTML = `<div class="col-span-3 text-center py-10 text-xs text-slate-500">
                    <div class="flex items-center justify-center gap-2 mb-1">${svgIcon('network', 'w-5 h-5 text-indigo-400')} <span>Nessuna relazione semantica ancora estratta.</span></div>
                    Usa il pulsante <strong>"+ Nuova Relazione"</strong> o avvia l'arricchimento batch per popolare il grafo.
                </div>`;
                return;
            }

            data.forEach(r => {
                const card = document.createElement('div');
                card.className = 'glass-panel p-3.5 rounded-xl border border-cardborder space-y-2 relative group hover:border-indigo-500/40 transition';
                card.innerHTML = `
                    <div class="flex items-center justify-between">
                        <span class="text-[10px] font-mono uppercase px-2 py-0.5 rounded bg-indigo-500/10 text-indigo-400 border border-indigo-500/20 font-bold">
                            ${escapeHtml(r.relation_type)}
                        </span>
                        <button type="button" data-action="delete-relation" data-id="${escapeHtml(r.id)}" title="Elimina relazione" class="text-slate-500 hover:text-rose-400 p-0.5 transition">${svgIcon('x', 'w-3 h-3')}</button>
                    </div>
                    <div class="flex items-center justify-between text-xs py-1">
                        <div class="flex-1">
                            <div class="font-bold text-slate-100">${escapeHtml(r.from_name)}</div>
                            <span class="text-[9px] text-slate-500 font-mono">${escapeHtml(r.from_category)}</span>
                        </div>
                        <div class="px-2 text-indigo-400">${svgIcon('arrow-right', 'w-3.5 h-3.5')}</div>
                        <div class="flex-1 text-right">
                            <div class="font-bold text-slate-100">${escapeHtml(r.to_name)}</div>
                            <span class="text-[9px] text-slate-500 font-mono">${escapeHtml(r.to_category)}</span>
                        </div>
                    </div>
                `;
                c.appendChild(card);
            });
        }

        function openNewRelationModal() {
            document.getElementById('relation-modal').classList.remove('hidden');
        }

        async function handleCreateRelation(e) {
            e.preventDefault();
            const from_entity = document.getElementById('new-rel-from').value.trim();
            const relation_type = document.getElementById('new-rel-type').value.trim();
            const to_entity = document.getElementById('new-rel-to').value.trim();

            const res = await fetch('/api/relations', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ from_entity, relation_type, to_entity })
            });
            if (res.ok) {
                closeModal('relation-modal');
                document.getElementById('relation-form').reset();
                fetchStats();
                loadRelations();
            } else {
                const err = await res.json();
                alert(err.detail || 'Errore durante la creazione della relazione');
            }
        }

        async function deleteRelation(relId) {
            if (!confirm('Eliminare questa relazione dal Knowledge Graph?')) return;
            const res = await fetch(`/api/relations/${encodeURIComponent(relId)}`, { method: 'DELETE' });
            if (res.ok) {
                fetchStats();
                loadRelations();
            }
        }

        // Delegated click handlers for safe data-* actions (#69)
        document.addEventListener('click', (ev) => {
            const btn = ev.target && ev.target.closest ? ev.target.closest('[data-action]') : null;
            if (!btn) return;
            const action = btn.dataset.action;
            if (action === 'toggle-stmt-type') {
                toggleStatementType(btn.dataset.id, btn.dataset.type);
            } else if (action === 'toggle-stmt-status') {
                toggleStatementStatus(btn.dataset.id, btn.dataset.current === '1');
            } else if (action === 'delete-stmt') {
                deleteStatement(btn.dataset.id);
            } else if (action === 'delete-entity') {
                deleteEntity(btn.dataset.id, btn.dataset.name);
            } else if (action === 'edit-block') {
                openMemoryBlockModal(btn.dataset.label);
            } else if (action === 'toggle-block') {
                toggleMemoryBlockActive(btn.dataset.label, btn.dataset.nextActive === '1');
            } else if (action === 'delete-block') {
                deleteMemoryBlock(btn.dataset.label);
            } else if (action === 'delete-relation') {
                deleteRelation(btn.dataset.id);
            }
        });

        // --- Curation: Decisions & Timeline (Issue #29) ---

