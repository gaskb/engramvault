# Changelog

All notable changes to **EngramVault** from `v2.0.0` onwards are documented in this file.

---

## [v3.1.0] — 2027-01-02
### Added
- Added per-IP sliding-window authentication rate limiting (`429 Too Many Requests` + `Retry-After`, configurable via `ENGRAMVAULT_AUTH_RATE_LIMIT_MAX`, `ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC`, `ENGRAMVAULT_AUTH_LOCKOUT_SEC`) on `POST /api/auth/login` and `POST /api/auth/bootstrap` (#83).
- Emitted a strict `Content-Security-Policy` header (`default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'`) across HTML and API routes (excluding `/docs` and `/redoc`) after migrating all ~120 inline `on*=` attributes and inline `<script>` blocks across `login.html`, `index.html`, and partials to allowlisted delegated event listeners (`login.js`, `core_query.js`) (#83).
- Added a live-database restore guard in `Database.restore_from()` (checking the server's `.serve.lock` POSIX flock and active SQLite write locks, with explicit `--force` override on `engramvault restore`) plus executable Docker backup helper `deploy/docker-backup.sh` and updated DR instructions in `SECURITY.{md,it.md}` (#83).
- Added query-scoped Core Memory Block filtering in `ContextRepository.build_agent_context()` (`engramvault_get_context` & `/api/v1/agent/context`): global blocks are always included while category-tagged blocks are filtered to query/fact-matched domains unless `include_all_blocks=true` or explicit `categories`/`blocks` are passed (#85).
- Added zero-LLM Core Memory Block update-draft helper (`GET /api/memory-blocks/{label}/draft-updates` and CLI `engramvault draft-block <label> [--apply]`) proposing newly verified facts/decisions within each block's character budget (#85).
- Hardened CI (`.github/workflows/ci.yml`) with `mypy engramvault/` (0 errors across all 91 modules, also fixing a silent `get_provider_config` bug in `jev.py`), `scripts/check_frontend.mjs` (JS syntax, CSP, Service Worker precache, delegated-action, and i18n checks), and a cached `fastembed-smoke` job testing real ONNX inference; recorded explicit maintenance/exit decisions for Jev System 1 and legacy regex extraction in `ARCHITECTURE.{md,it.md}` (#85).

### Performance
- Added thread-safe, write- and `PRAGMA data_version`-invalidated `KnowledgeVectorCache` (vectorized NumPy cosine scoring) shared by `KnowledgeSearchRepository` and `knowledge/dedup.py`, eliminating repeated pure-Python full-table vector scans during search and batch enrichment (#84).
- Vectorized chunk BLOB validation in `HybridSearcher` and added an incremental chunk-append fast path (`vector_full_epoch` vs `vector_epoch`) so append-only conversation syncs no longer trigger full chunk matrix reloads (#84).
- Converted blocking `async def` routes in `web/routes/agent.py` and `web/routes/security.py` to sync `def` so FastAPI offloads SQLite/ONNX work to its threadpool, and added tracked connection cleanup via `Database.close()` (invoked cleanly in FastAPI `lifespan` shutdown) (#84).

### Italiano
- Aggiunto rate limiting per IP a finestra mobile (`429 Too Many Requests` + `Retry-After`, configurabile tramite `ENGRAMVAULT_AUTH_RATE_LIMIT_MAX`, `ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC`, `ENGRAMVAULT_AUTH_LOCKOUT_SEC`) su `POST /api/auth/login` e `POST /api/auth/bootstrap` (#83).
- Introdotto header `Content-Security-Policy` rigoroso senza `unsafe-inline` per gli script (`script-src 'self'; object-src 'none'; frame-ancestors 'none'`) dopo aver migrato tutti gli handler inline `on*=` e gli `<script>` inline di `login.html`, `index.html` e partials a listener delegati in `login.js` e `core_query.js` (#83).
- Aggiunta guardia contro il ripristino su server live in `Database.restore_from()` (controllo flock `.serve.lock` e lock SQLite, con flag esplicito `--force` su `engramvault restore`) più lo script `deploy/docker-backup.sh` e guida DR aggiornata in `SECURITY.{md,it.md}` (#83).
- Aggiunta `KnowledgeVectorCache` (cache NumPy thread-safe invalidata da mutazioni e `PRAGMA data_version`) condivisa tra `KnowledgeSearchRepository` e `knowledge/dedup.py`, vettorizzata la validazione dei chunk in `HybridSearcher` con append incrementale senza reload completi sui nuovi sync, convertite a `def` sincrono le route bloccanti in `agent.py` e `security.py`, e aggiunto `Database.close()` con chiusura pulita in shutdown FastAPI (#84).
- Aggiunto filtraggio automatico per query dei Core Memory Blocks in `engramvault_get_context` e `/api/v1/agent/context` (blocchi globali sempre inclusi, blocchi di categoria filtrati ai domini pertinenti, override con `include_all_blocks=true`), helper zero-LLM per bozze di aggiornamento blocchi (`GET /api/memory-blocks/{label}/draft-updates` e CLI `engramvault draft-block <label> [--apply]`), rafforzata la CI con `mypy engramvault/`, `scripts/check_frontend.mjs` e job `fastembed-smoke` reale, e documentata in `ARCHITECTURE.{md,it.md}` la decisione architetturale su Jev System 1 ed estrattore regex (#85).

## [v3.0.1] — 2027-01-02
### Fixed
- Handled `partial_conflict` responses in `AntigravitySyncer` and `ClaudeCodeSyncer` so non-conflicting sessions in a batch are persisted to `sync_state.json` (stopping infinite re-upload loops under scoped `memory:write` tokens) and only conflicting sessions are reported as errors; tracked `enriched_message_count` and switched unenriched queries to `json_extract` so incrementally appended conversations automatically re-enter batch enrichment on newly added turns (#80).
- Protected `USER_CONFIRMED` and manual (`source_conversation_id IS NULL`) statements, decisions, and entities by default during `--rebuild` (with explicit `--wipe-all` / `wipe_all=True` opt-in for full resets) and added `res.ok` error checks to `startEnrich()` / `stopEnrich()` in `ingest.js`; propagated `update_entity()` renames atomically to `statements.subject`, `statements.object` (`object_entity_id`), FTS5, and embeddings while returning `409 Conflict` on duplicate names; added `verification_events` audit entries on Core Memory Block updates via both REST (`PATCH /api/memory-blocks/{label}`) and MCP (`engramvault_update_block`) (#81).
- Fixed PWA `service-worker.js` to cache and serve versioned `?v=` static assets (`ignoreSearch: true`, normalized `url.pathname` cache key); enabled `uvicorn` reverse-proxy header handling (`--proxy-headers`, `--forwarded-allow-ips`, `ENGRAMVAULT_PROXY_HEADERS`, `ENGRAMVAULT_FORWARDED_ALLOW_IPS`) so HTTPS reverse proxies emit `Secure` session cookies and `https://` URLs; wired CLI `engramvault enrich --provider` through `SettingsManager.get_llm_client()` and fixed `engramvault reindex` output keys (`reindexed_chunks`, `reindexed_statements`, `reindexed_decisions`); aligned `ARCHITECTURE.{md,it.md}` default FastEmbed model name (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`), stopped excluding `gemini-2.5-flash` during Gemini model refresh, and removed unused imports in `engramvault/web/app.py` (#82).

### Italiano
- Gestite le risposte `partial_conflict` in `AntigravitySyncer` e `ClaudeCodeSyncer` salvando nello stato i file non in conflitto (fermando il loop infinito di re-upload con token `memory:write`) e segnalando solo le sessioni in conflitto; tracciato `enriched_message_count` e sostituito il `LIKE` JSON con `json_extract` così le conversazioni aggiornate incrementalmente rientrano nel batch enrichment sui nuovi turni (#80).
- Protetti di default i record `USER_CONFIRMED` e manuali (`source_conversation_id IS NULL`) durante `--rebuild` (con flag esplicito `--wipe-all` per azzeramento totale) e aggiunti controlli `res.ok` su `startEnrich()`/`stopEnrich()` in `ingest.js`; propagata la rinomina entità in `update_entity()` su `statements.subject`, `statements.object`, FTS5 ed embedding con risposta `409 Conflict` sui duplicati; aggiunto l'audit in `verification_events` sugli aggiornamenti dei Core Memory Blocks via REST e MCP (#81).
- Corretto `service-worker.js` per gestire gli asset statici con cache-busting `?v=` (`ignoreSearch: true`); abilitati gli header reverse-proxy HTTPS su `uvicorn` (`--proxy-headers`, `ENGRAMVAULT_FORWARDED_ALLOW_IPS`) così i deploy dietro Nginx/Caddy/Traefik emettono cookie `Secure` e URL `https://`; instradato `engramvault enrich --provider` tramite `SettingsManager.get_llm_client()` e corretti i contatori stampati da `engramvault reindex`; riallineato il modello FastEmbed in `ARCHITECTURE.{md,it.md}` (`paraphrase-multilingual-MiniLM-L12-v2`), rimossa l'esclusione di `gemini-2.5-flash` dal fetch live Gemini e rimossi gli import inutilizzati in `engramvault/web/app.py` (#82).

## [v3.0.0] — 2027-01-02
### BREAKING CHANGES
- Removed the 11 deprecated `memoria_*` MCP tool aliases from `tools/list` and tool dispatch — MCP `2.0` now exposes exclusively the 11 canonical `engramvault_*` tools, halving per-turn schema token overhead (#79). Update any MCP client prompts or custom rules still referencing `memoria_*` to `engramvault_*`.
- Dropped the emptied legacy `relations` SQLite table via schema migration `v10` (`drop_legacy_relations_table`, after `v5` migrates all legacy edges into `statements.object_entity_id`) (#79).

### Changed
- Replaced raw LaTeX arrows (`$\rightarrow$`, `$\xrightarrow$`) in MCP Markdown outputs with clean Unicode arrows (`→`), deleted 6 unreferenced theme CSS files, updated `service-worker.js` cache key to `engramvault-shell-v3.0.0`, removed stale `Engram AI` / `v2.0.1` template fallbacks, and added `?v={{ ui_version }}` cache-busting to static CSS/JS imports (#79).
- Rewrote `ARCHITECTURE.md` / `ARCHITECTURE.it.md` and `SECURITY.md` / `SECURITY.it.md` for `v3.0`, fixed `README.md` / `README.it.md` (`PATCH /api/memory-blocks/{label}`, `ENGRAMVAULT_JEV_TIMEOUT=12.0`, localized IT links), reconciled root `docker-compose.yml` and `deploy/docker-compose.yml`, fixed `scripts/eval_retrieval.py` to run out of the box against `benchmarks/retrieval_golden.json`, upgraded `seed_data.py` to seed Core Memory Blocks and Knowledge Graph Relations alongside demo conversations, and scrubbed legacy audio/ham-radio placeholders from UI templates, locales, and MCP schemas (#78).
- Completed `v3.0.0` release readiness verification (clean-room Docker & migration checks, backup/restore drill, retrieval benchmark, and coordinated GitHub Release) (#56).

### Italiano
- **BREAKING CHANGE**: rimossi gli 11 alias MCP deprecati `memoria_*` da `tools/list` e dal dispatcher — MCP `2.0` espone ora esclusivamente gli 11 tool canonici `engramvault_*` dimezzando il costo in token dello schema (#79). Aggiorna eventuali prompt o regole client che richiamano ancora `memoria_*`.
- **BREAKING CHANGE**: eliminata la tabella SQLite legacy vuota `relations` tramite la migrazione `v10` (`drop_legacy_relations_table`) (#79).
- Sostituite le frecce LaTeX negli output Markdown MCP con frecce Unicode (`→`), rimossi 6 file CSS tema inutilizzati, aggiornato `service-worker.js` a `v3.0.0` e aggiunto cache-busting `?v={{ ui_version }}` sugli asset statici (#79).
- Riscritti `ARCHITECTURE.{md,it.md}` e `SECURITY.{md,it.md}` per la `v3.0`, corretti `README.{md,it.md}`, allineati `docker-compose.yml` e `deploy/docker-compose.yml`, reso `scripts/eval_retrieval.py` eseguibile out-of-the-box su `benchmarks/retrieval_golden.json`, arricchito `seed_data.py` con Core Memory Blocks e relazioni del grafo, e ripuliti i placeholder legacy audio/radio (#78, #56).

## [v2.29.4] — 2027-01-02
### Added
- Added `engramvault restore <backup_path>` (`Database.restore_from`) with `PRAGMA integrity_check`, required-table validation, automatic pre-restore safety snapshot, atomic WAL/SHM replacement, and explicit `.engramvault.key` / `ENGRAMVAULT_MASTER_KEY` diagnostics; added `engramvault reindex` CLI command and an **Online Vault Backups** card in Admin Settings UI (`GET /api/admin/backups`, `POST /api/admin/backup`) (#77).

### Fixed
- Fixed live EN ↔ IT language switching (`window.currentLang` sync and real `#tab-*` visibility checks without extraneous API fetches), completed all 29 missing UI keys in `en.json` and `it.json`, preserved the onboarding SVG icon, added consistent `res.ok` error handling across all Web UI fetch paths, added a Web UI **Log Out** button, refreshed active browser admin session cookies on password rotation, added an HTTP-LAN-safe `copyToClipboard()` fallback, wired drag-and-drop file selection on Ingest, updated `/api/onboarding/mcp-config` server key to `"engramvault"`, fixed `tab_ask.html` initial verified-facts KPI, and added `role="dialog" aria-modal="true"` + Escape-to-close on all modals (#76).
- Fixed CLI operational gaps: skipped local `vault.db`/`.bootstrap`/`.engramvault.key` creation on `sync --remote` and `restore`, added `--api-token` to `sync claude-code` and `sync antigravity`, wired `engramvault enrich` through `SettingsManager` with `openrouter`/`ollama` support, fixed `engramvault decisions --status` filtering; added `fastembed` to `pyproject.toml`, excluded `pytest` from production Docker images and increased `HEALTHCHECK --start-period` to `60s`, sanitized `deploy/systemd/engramvault-sync.service`, and added `ENGRAMVAULT_API_TOKEN` support to macOS LaunchAgent sync scripts/plists (#77).

### Italiano
- Aggiunti `engramvault restore <backup_path>` (`Database.restore_from`) con `PRAGMA integrity_check`, snapshot automatico pre-ripristino, sostituzione atomica con pulizia WAL/SHM e diagnostica esplicita su `.engramvault.key` / `ENGRAMVAULT_MASTER_KEY`; aggiunti il comando CLI `engramvault reindex` e la card **Backup Online del Vault** nelle Impostazioni Admin (#77).
- Corretto lo switch lingua EN ↔ IT live (`window.currentLang` sincronizzato e refresh solo del tab visibile), aggiunte tutte le 29 chiavi mancanti in `en.json` e `it.json`, preservata l'icona SVG di onboarding, aggiunto controllo `res.ok` coerente su tutte le chiamate JS, aggiunto il pulsante **Esci** in Web UI, rinnovato il cookie admin attivo al cambio password, introdotto `copyToClipboard()` compatibile con LAN HTTP, collegato il drag-and-drop reale in Ingest, aggiornato `/api/onboarding/mcp-config` da `"memoria"` a `"engramvault"`, allineato il KPI iniziale di `tab_ask.html` e aggiunti `role="dialog" aria-modal="true"` + chiusura con `Escape` su tutte le modali (#76).
- Corretti i bug CLI: inizializzazione lazy del DB locale (nessun `vault.db`/`.bootstrap` locale su `sync --remote`), flag `--api-token` sui syncer, `engramvault enrich` collegato a `SettingsManager` con supporto `openrouter`/`ollama`, filtro `--status` in `decisions`; aggiunto `fastembed` a `pyproject.toml`, rimosso `pytest` dall'immagine Docker di produzione con `HEALTHCHECK --start-period=60s`, ripulito `deploy/systemd/engramvault-sync.service` e aggiunto il supporto `ENGRAMVAULT_API_TOKEN` agli script/plist macOS (#77).

## [v2.29.3] — 2027-01-02
### Added
- Persisted bounded immutable `source_excerpt` (up to 500 chars) on newly extracted/created `statements` and `decisions` (SQLite migration `v9`) so original evidence stays auditable alongside `DISPUTED` (`SOURCE_CHANGED`) after source edits/truncations while clearing excerpts on intentional conversation deletion; made `update_with_chunks()` and `ingest_source()` incremental for unchanged message prefixes (preserving existing prefix chunks/embeddings), fixed `deduplicate_by_external_ref()` to preserve message `sequence_order` provenance via `keep_msg_by_seq`, and added per-conversation `append_only` conflict reporting (`partial_conflict`) on batch syncs (#54).

### Fixed
- Fixed `get_stats()["relations"]` to count active non-rejected unified graph edges in `statements`, fixed `cleanup_heuristic_noise()` so entities referenced only via `statements.object_entity_id` are never deleted, scoped `merge_entities()` edge deduplication to the target entity while prioritizing trusted verification states over `PENDING`/`REJECTED`, invalidated/recomputed stale knowledge embeddings on statement/decision edits and entity merges, added `WHEN` guards to `statements_au`/`decisions_au` FTS5 triggers (migration `v8`), exposed `statements`/`decisions` embedding counts in `GET /api/embeddings/status`, and fixed `scripts/extract_relations.py` and `scripts/recluster_categories.py` (#74).
- Deduplicated LLM-extracted facts and decisions in `KnowledgeEnricher` to prevent duplicate `PENDING` review cards across batch runs, aligned `/context` category filtering for decisions with `taxonomy.py` keywords without unrelated backfill, injected active Core Memory Blocks into `/ask` (`execute_synthetic`) with approximate token-based budget sizing (`4 bytes/token`) and SQL-filtered entity matching, added query-token and `REJECTED` filtering to `QueryPlanner.execute_structured()`, and fixed `JevSystemOneEngine.rerank_chunks()` to pass `chunk_text` and `conv_title` (#75).

### Italiano
- Salvato un `source_excerpt` immutabile limitato (fino a 500 caratteri) su `statements` e `decisions` (migrazione SQLite `v9`) per mantenere leggibile l'evidenza originale insieme a `DISPUTED` (`SOURCE_CHANGED`) dopo modifiche/troncamenti della chat, azzerandolo invece alla cancellazione intenzionale della conversazione; resi incrementali `update_with_chunks()` e `ingest_source()` quando il prefisso dei messaggi è invariato (preservando chunk ed embedding esistenti), corretto `deduplicate_by_external_ref()` per preservare `sequence_order` tramite `keep_msg_by_seq`, e aggiunto il report per-conversazione dei conflitti `append_only` (`partial_conflict`) nei batch sync (#54).
- Corretto `get_stats()["relations"]` sugli archi attivi unificati in `statements`, protette le entità referenziate da `object_entity_id` in `cleanup_heuristic_noise()`, circoscritta la deduplica di `merge_entities()` all'entità target privilegiando gli stati verificati rispetto a `PENDING`/`REJECTED`, invalidati/ricalcolati gli embedding obsoleti su edit e merge, aggiunte guardie `WHEN` ai trigger FTS5 `statements_au`/`decisions_au` (migrazione `v8`), esposti i conteggi embedding di `statements`/`decisions` in `GET /api/embeddings/status`, e corretti `scripts/extract_relations.py` e `scripts/recluster_categories.py` (#74).
- Deduplicati fatti e decisioni estratti via LLM in `KnowledgeEnricher`, allineato il filtro categorie di `/context` sulle decisioni tramite le keyword di `taxonomy.py` senza backfill non pertinente, iniettati i Core Memory Blocks attivi in `/ask` con budget basato sui token (`4 byte/token`) e lookup entità in SQL, aggiunti filtri per query e stato `REJECTED` in `QueryPlanner.execute_structured()`, e corretto `JevSystemOneEngine.rerank_chunks()` su `chunk_text` e `conv_title` (#75).

## [v2.29.2] — 2027-01-02
### Fixed
- Fixed FastEmbed cold-start vector search on the Knowledge Layer (`statements` & `decisions` now embed the query once before checking `current_space()`), unified all consumers onto a single process-wide shared `EmbeddingEngine` (eliminating duplicate ONNX models in RAM and per-file reloads), moved write-time knowledge embeddings outside SQLite `BEGIN IMMEDIATE` locks, and reused stored BLOBs in `dedup.py` (#71).
- Honored `ENGRAMVAULT_LLM_PROVIDER`, `ENGRAMVAULT_LLM_API_KEY`, `ENGRAMVAULT_LLM_MODEL`, and `ENGRAMVAULT_LLM_BASE_URL` (plus `ollama` alias) across `SettingsManager`, `llm/factory.py`, and all 7 LLM providers; stopped treating unconfigured default `localhost:11434` Ollama as active on clean containers; prevented transient LLM errors (`429`/`5xx`/timeout/`ConnectError`) from permanently marking conversations as `enriched: true` (#72).
- Stopped the infinite `.err.txt` loop in `DropFolderWatcher` and added concurrency locking + immediate manual scan (`POST /api/ingest/scan`); respected `#65` in `POST /api/ingest` (skipping regex heuristics when an LLM is configured) and preserved sanitized upload basenames; fixed Gemini Takeout deterministic `external_ref` & English `"Prompted "` prefix, Claude Code `"message": null` guard, ChatGPT split `conversations-*.json` / null-timestamp handling, and syncer pre-upload `stat()` + atomic state persistence + non-zero error exit (#73).

### Italiano
- Risolto il bug cold-start di FastEmbed sulla ricerca vettoriale del Knowledge Layer (query embeddata una sola volta prima del check `current_space()`), unificati tutti i consumatori su un unico `EmbeddingEngine` condiviso per processo (eliminando copie duplicate del modello ONNX in RAM e reload per singolo file), spostata l'inferenza fuori dai lock `BEGIN IMMEDIATE` SQLite e riutilizzati i BLOB salvati in `dedup.py` (#71).
- Rese effettive `ENGRAMVAULT_LLM_PROVIDER`, `ENGRAMVAULT_LLM_API_KEY`, `ENGRAMVAULT_LLM_MODEL` e `ENGRAMVAULT_LLM_BASE_URL` (incluso alias `ollama`) in `SettingsManager`, `llm/factory.py` e tutti i 7 provider LLM; evitato il falso default attivo su `localhost:11434` nei container puliti; impedito agli errori LLM transitori (`429`/`5xx`/timeout/`ConnectError`) di marcare permanentemente le conversazioni come `enriched: true` (#72).
- Fermato il loop infinito `.err.txt` in `DropFolderWatcher` con lock di concorrenza e scansione manuale immediata; rispettata `#65` in `POST /api/ingest` preservando il basename originale degli upload; corretti `external_ref` deterministico e prefisso `"Prompted "` su Gemini Takeout, guard `"message": null` su Claude Code, export multi-file `conversations-*.json` su ChatGPT, e `stat()` pre-upload + salvataggio atomico stato + exit code di errore nei syncer (#73).

## [v2.29.1] — 2027-01-01
### Security
- Enforced `memory:curate` scope and `verification_events` audit logging on `POST /api/v1/agent/forget`, MCP `engramvault_forget_fact`, and MCP `engramvault_update_block`, blocking untrusted `memory:write` tokens from invalidating verified facts or overwriting curated Core Memory Blocks, while aligning Open LAN read access on `GET /api/memory-blocks` (#68).
- Eliminated Stored and DOM XSS vectors across custom themes (`/api/themes` strict hex/ID validation + DOM-safe menu rendering), Admin Settings LLM cards/connection test output, and inline `onclick` handlers across `knowledge.js` and `decisions_vault.js` (migrated to delegated `data-*` event handlers) (#69).
- Extended zip-bomb validation (`validate_zip_archive` + bounded streaming `read_safe_zip_member`) to ChatGPT, Claude, and Gemini ZIP adapters; fixed `.no-vault` privacy leaks by replacing raw `conversation_summaries.db` uploads in `AntigravitySyncer` with batch-filtered `summaries.json`, fixing quoted URI detection, fixing `ClaudeCodeSyncer` `subagents/*.jsonl` and hyphenated workspace path resolution, and merging all existing `SyncFilter` default ignore files (#70).

### Italiano
- Applicato lo scope `memory:curate` e il tracciamento in `verification_events` su `POST /api/v1/agent/forget`, MCP `engramvault_forget_fact` e MCP `engramvault_update_block`, impedendo a token `memory:write` non fidati di invalidare fatti verificati o sovrascrivere i Core Memory Blocks, e allineato l'accesso in lettura Open LAN su `GET /api/memory-blocks` (#68).
- Eliminati vettori Stored e DOM XSS su temi custom (validazione rigorosa hex/ID in `/api/themes` e rendering DOM sicuro nel menu temi), card/test connessione LLM in Impostazioni Admin e handler `onclick` inline in `knowledge.js` e `decisions_vault.js` (migrati a listener delegati `data-*`) (#69).
- Estesa la protezione anti zip-bomb (`validate_zip_archive` + lettura streaming limitata `read_safe_zip_member`) agli adapter ZIP di ChatGPT, Claude e Gemini; chiusi i leak di privacy `.no-vault` sostituendo l'invio integrale di `conversation_summaries.db` in `AntigravitySyncer` con `summaries.json` filtrato sul batch, correggendo la scansione URI nei JSONL, la risoluzione `subagents/*.jsonl` e path con trattini in `ClaudeCodeSyncer`, e il merge di tutti i file ignore predefiniti in `SyncFilter` (#70).

## [v2.29.0] — 2027-01-01
### Changed
- Improved mobile responsive layout and touch usability across all 6 views (375px–430px viewports, Dark & Light themes): compact sticky mobile header with collapsible drawer, fixed 4-tab bottom navigation bar for daily views, responsive wrapping on Ask/Knowledge/Decisions/Vault/Ingest/Settings toolbars, scrollable `90dvh` modals, and `overflow-x: clip` (#67).
- Rebuilt vendored `engramvault/web/static/css/tailwind.css` via `frontend` build pipeline so CI `frontend` asset sync passes cleanly (fixing the `v2.28.0` CI frontend diff failure).
- Rewrote bilingual `README.md` and `README.it.md` to reflect the current `v2.28+` two-layer architecture, Core Memory Blocks, unified Knowledge Graph, canonical `engramvault_*` MCP 2.0 tool surface, scoped credentials, and mobile PWA (#55).

### Italiano
- Migliorati layout responsive mobile e usabilità touch su tutte le 6 viste (viewport 375px–430px, temi Dark e Light): header mobile compatto sticky con menu a cassetto, barra fissa in basso per le 4 viste giornaliere, wrapping responsive su barre di ricerca/filtri/azioni, modali scorrevoli `90dvh` e `overflow-x: clip` (#67).
- Rigenerato l'asset vendored `engramvault/web/static/css/tailwind.css` tramite la build `frontend`, risolvendo il fallimento del job CI `frontend` su `v2.28.0`.
- Riscritti `README.md` e `README.it.md` per rispecchiare fedelmente l'architettura attuale a due livelli (`v2.28+`), Core Memory Blocks, Grafo Unificato, tutti gli 11 tool MCP canonici `engramvault_*`, credenziali scoped e PWA mobile (#55).

## [v2.28.0] — 2027-01-01
### Added
- Core Memory Blocks (`memory_blocks`, SQLite migration v7) with explicit per-block `max_chars` budget validation (`422` on overflow in both `replace` and `append`), REST CRUD `/api/memory-blocks`, automatic injection at the top of `/api/v1/agent/context` (supporting `blocks` and `categories` + global blocks), MCP tools `engramvault_get_blocks` / `engramvault_update_block`, and bilingual Core Memory UI with live character counter (#37).
- Canonical `engramvault_*` MCP tool names across the entire tool surface, preserving legacy `memoria_*` names as backwards-compatible `[DEPRECATED]` aliases with deprecation warning logs (#66).

### Italiano
- Core Memory Blocks (`memory_blocks`, migrazione SQLite v7) con budget caratteri `max_chars` esplicito (`422` in caso di sforamento su `replace` e `append`), CRUD REST `/api/memory-blocks`, inclusione automatica in testa a `/api/v1/agent/context` (con filtro `blocks` e `categories` + blocchi globali), tool MCP `engramvault_get_blocks` / `engramvault_update_block` e vista UI bilingue con contatore live (#37).
- Nomi canonici `engramvault_*` per tutti i tool MCP, mantenendo i precedenti `memoria_*` come alias `[DEPRECATED]` retrocompatibili con warning nei log (#66).

## [v2.27.0] — 2026-12-31
### Added
- Unified Knowledge Graph relations directly into `statements` via `object_entity_id` (SQLite migration v5), giving graph edges full `verification_status`, SCD Type 2 temporal history, and conflict/review support while migrating legacy `relations` rows safely as `PENDING` (#36).
- Non-destructive invalidation tool `memoria_forget_fact` and REST endpoint `POST /api/v1/agent/forget` with safe multi-match disambiguation and non-destructive `notes` appending (#36).
- Persisted FastEmbed vectors (`embedding`, `embedding_space_id`) on `statements` and `decisions` (SQLite migration v6), enabling hybrid FTS5 + Vector (RRF) Knowledge Layer search, vector-backed cross-lingual semantic deduplication, and automatic reindex backfill (#64).
### Performance
- Optimized `Dockerfile` multi-arch builds with `--no-compile`, pre-installed `setuptools`, and `--no-build-isolation --no-deps --no-compile`.

### Italiano
- Unificate le relazioni del Knowledge Graph dentro `statements` tramite `object_entity_id` (migrazione SQLite v5): gli archi del grafo ereditano `verification_status`, storico temporale SCD Type 2 e Review Queue, con migrazione sicura delle vecchie righe `relations` in stato `PENDING` (#36).
- Aggiunto tool MCP `memoria_forget_fact` ed endpoint REST `POST /api/v1/agent/forget` per l'invalidazione non distruttiva (`is_current=0`, `valid_until=now`) con disambiguazione sicura su match multipli (#36).
- Vettori FastEmbed salvati su `statements` e `decisions` (migrazione SQLite v6) con ricerca ibrida FTS5 + Vettori (RRF) sul Knowledge Layer, deduplica semantica vettoriale (sinonimi e IT/EN) e backfill integrato nel reindex (#64).
- Ottimizzato il `Dockerfile` per build multi-arch più rapide (`--no-build-isolation --no-deps --no-compile`).

## [v2.26.0] — 2026-12-31
### Fixed
- Stopped backfilling unrelated facts and decisions in `build_agent_context` when `query` is provided, keeping query-scoped agent context focused (#63).
- Disabled heuristic regex extraction during ingest and batch enrichment whenever an LLM provider is explicitly configured; offline heuristic fallback now always writes records as `PENDING` instead of `SOURCE_VERIFIED` (#65).
- Removed the accidental `"feature": "audio_interface"` category remapping in `KnowledgeRepository` (#61).
### Changed
- Removed hardcoded legacy audio/cassette regexes, personal author strings, and niche default categories from core runtime modules, moving domain-specific audio/radio taxonomy definitions to `examples/taxonomy.homelab-audio.json` (#61).
- Tightened LLM `CLAIM` extraction criteria with explicit inclusion/exclusion rules, deterministic entity-grounding post-filtering (`is_valid_claim_candidate`), and write-time deduplication (#62).

### Italiano
- Eliminato il backfill di fatti e decisioni estranei in `build_agent_context` quando viene fornita una `query`, mantenendo il contesto degli agenti focalizzato (#63).
- Disattivata l'estrazione euristica a regex durante ingest ed enrichment quando un provider LLM è configurato esplicitamente; il fallback euristico offline ora registra sempre i candidati come `PENDING` anziché `SOURCE_VERIFIED` (#65).
- Rimosso il bug di rimappatura `"feature": "audio_interface"` in `KnowledgeRepository` (#61).
- Rimossi residui cablati di esperimenti audio/cassette, riferimenti personali e categorie di nicchia dai moduli core, spostando la tassonomia specialistica audio/radio in `examples/taxonomy.homelab-audio.json` (#61).
- Resa selettiva l'estrazione AI dei `CLAIM` con prompt restrittivo, filtro deterministico di entity-grounding (`is_valid_claim_candidate`) e deduplica in scrittura (#62).

## [v2.25.3] — 2026-12-30
### Added
- Guided human-readable Review Queue cards (EN/IT) for conflict resolution (`Keep only Fact 1`, `Keep only Fact 2`, `Keep both`, `Delete both`), fact verification (`Yes, it's a fact`, `No, discard`, `Was true in the past`, `Edit`), and decisions.
- Atomic conflict resolution endpoint `POST /api/curation/review/resolve-conflict` with side-by-side `conflict_context` in `GET /api/curation/review-queue` (allowing `keep_both` for non-boolean conflicts and rejecting opposite boolean contradictions with `409`).
- Author quick-filter (`author=agent|user|assistant`) in `GET /api/curation/review-queue` and the Review Queue UI.

### Italiano
- Schede guidate e leggibili (IT/EN) nella Review Queue per conflitti (`Mantieni solo Fatto 1`, `Mantieni solo Fatto 2`, `Mantieni entrambi`, `Elimina entrambi`), verifica fact (`Sì, è un fact`, `No, scarta`, `Era vero in passato`, `Modifica`) e decisioni.
- Nuovo endpoint atomico `POST /api/curation/review/resolve-conflict` con `conflict_context` affiancato in `GET /api/curation/review-queue` (`keep_both` consentito su tutti i conflitti non booleani; rifiutato con `409` solo su contraddizioni booleane opposte).
- Filtro rapido per autore (`author=agent|user|assistant`) in `GET /api/curation/review-queue` e nella UI della Review Queue.

## [v2.25.2] — 2026-12-30
### Fixed
- Excluded encyclopedic `CLAIM` records extracted from assistant replies from the default Review Queue and pending counter (available via opt-in `include_assistant_claims=true`), focusing curation on personal `FACT`s, agent proposals, `DECISION`s, and conflicts.
### Added
- Text search (`q`) across subject, predicate, object, notes, topic, and rationale in `GET /api/curation/review-queue` and the Review Queue UI, plus visible type badges (`FACT` / `CLAIM` / `DECISION`) and contextual notes/rationale on every review card.

### Italiano
- Esclusi di default i `CLAIM` enciclopedici estratti dalle risposte dell'assistente dalla Review Queue e dal contatore pending (riattivabili con `include_assistant_claims=true`), concentrando la revisione su `FACT` personali, proposte degli agenti, `DECISION` e conflitti.
- Aggiunta ricerca testuale (`q`) su soggetto, predicato, oggetto, note, topic e motivazione in `GET /api/curation/review-queue` e nella UI della Review Queue, oltre a badge tipo (`FACT` / `CLAIM` / `DECISION`) e visualizzazione delle note/motivazioni direttamente su ogni card.

## [v2.25.1] — 2026-12-30
### Security
- Bounded ZIP archive extraction in `safe_extract_zip` (max uncompressed bytes, max member count, and max compression ratio) to prevent zip-bomb disk exhaustion during ingest (#27, #35).
### Added
- Regression guard tests covering explicit `web_api_scope()` classification for every registered `/api/*` route and legacy `v1 → latest` SQLite migration backfill (`_m002_knowledge_verification`).
- Documented local frontend Tailwind/vendor asset rebuild instructions in `CONTRIBUTING.md` and `CONTRIBUTING.it.md`.

### Italiano
- Limiti di sicurezza sull'estrazione archivi ZIP in `safe_extract_zip` (dimensione massima decompressa, numero massimo di file e rapporto di compressione) contro zip bomb durante l'ingest (#27, #35).
- Aggiunti test di guardia per la classificazione esplicita di ogni route `/api/*` in `web_api_scope()` e per la migrazione legacy SQLite `v1 → latest` (`_m002_knowledge_verification`).
- Documentato il comando di rebuild locale per gli asset vendored Tailwind/frontend in `CONTRIBUTING.md` e `CONTRIBUTING.it.md`.

## [v2.25.0] — 2026-12-30
### Added
- Individually revocable, hashed agent credentials with independent REST/MCP scopes and explicit legacy compatibility (#51).
- Protected new deployments, owner-only one-time bootstrap, explicit agent access policy and administrative credential settings (#52).
- Local pinned Tailwind CSS, Marked and DOMPurify, system fonts, and static-only PWA offline caching (#53).
### Security
- Protect credential configuration, reject URL credentials and stale legacy sessions, sanitize validation errors and prevent unauthorized MCP fallback. Existing configured vaults retain their prior access policy until explicitly changed.

### Italiano
- Credenziali agenti individuali revocabili e memorizzate come digest con permessi REST/MCP indipendenti e compatibilità legacy (#51).
- Nuove installazioni protette, bootstrap monouso riservato al proprietario, politica di accesso agenti esplicita e impostazioni credenziali amministrative (#52).
- Tailwind CSS, Marked e DOMPurify locali e versionati, font di sistema e cache PWA soltanto statica (#53).
- Configurazione credenziali protetta, credenziali in URL rifiutate, sessioni legacy invalidate al bootstrap e fallback MCP protetto. L’accesso delle installazioni esistenti resta compatibile fino a modifica esplicita.

## [v2.24.0] — 2026-12-29
### Added
- Shared bounded synthesis evidence, including verification status, historical records, decisions, graph provenance, archived excerpts and stable citations (#48).
- Synthetic bilingual retrieval and SQLite scaling benchmark with reproducible commands and measured results (#50).
### Fixed
- Retrieval evaluation distinguishes true Recall@K from Hit Rate@K, with deduplicated units and explicit legacy semantics (#49).
- Citation validation and safe rendering of archived content (#48).
- Update cryptography to a supported patched range following the release image scan.

### Italiano
- Evidenze condivise e limitate per la sintesi, con verifica, storico, decisioni, provenienza delle relazioni, estratti e citazioni stabili (#48).
- Benchmark sintetico bilingue di retrieval e scalabilità SQLite con comandi riproducibili e risultati misurati (#50).
- Recall@K distinta da Hit Rate@K, deduplicazione delle unità e semantica legacy esplicita (#49).
- Validazione delle citazioni e rendering sicuro dei contenuti archiviati (#48).
- Aggiornamento di cryptography a un intervallo corretto dopo la scansione dell’immagine di rilascio.

## [v2.23.0] — 2026-12-29
### Added
- Persisted embedding-space identity and compatible-only vector retrieval; legacy vectors remain unclassified (#45).
- Explicit degraded embedding outcomes and BM25 fallback during dense backend failures (#46).
- Resumable, leased reindex generations with progress and retry in Settings and the API (#47).

### Italiano
- Identità persistente dello spazio degli embedding e ricerca vettoriale compatibile; vettori storici di provenienza sconosciuta (#45).
- Stato degradato esplicito e ricerca BM25 in caso di guasto del backend denso (#46).
- Reindicizzazione riprendibile con lease, progresso e tentativi successivi nei Settings e via API (#47).

## [v2.22.0] — 2026-12-28
### Added
- Independent knowledge verification with SQLite migration, review history, pending agent writes and optional delegated trust (#39, #40).
- Existing Review Queue supports pending filters, evidence, edit, confirm/reject and bulk actions (#41).
### Fixed
- Predicate-aware conflict detection and atomic supersession of accepted singleton/boolean facts (#42, #43).
- Verified inventory and agent context exclude unverified ownership and label historical or negative information appropriately (#44).

### Italiano
- Stato di verifica indipendente con migrazione SQLite, cronologia delle revisioni, proposte degli agenti e delega opzionale (#39, #40).
- Review Queue esistente estesa con filtri, fonti, modifica, conferma/rifiuto e azioni multiple (#41).
- Conflitti basati sulla semantica dei predicati e sostituzione atomica dei fatti confermati (#42, #43).
- Inventario e contesto filtrano le conoscenze non verificate e rappresentano gli stati storici o negativi correttamente (#44).

## [v2.21.0] — 2026-12-18
### Added
- **Native OpenRouter Provider**: Full multi-model gateway support (`OpenRouterProvider`, `https://openrouter.ai/api/v1`) in Settings UI, live model fetcher, and LLM factory.
- **LLM Error Visibility & Billing/Auth Guard (#33)**: Visible amber warning banner in Ask UI whenever the active LLM falls back to the local rule engine (e.g. `HTTP 402: Insufficient Balance`), and automatic stop of Batch Enrich on fatal `401`/`402`/`403` errors without falsely marking conversations as enriched.
- **Query Mode Hover Tooltips (#34)**: Accessible hover/focus popovers (`role="tooltip"`) on `Auto`, `Synthetic`, `Structured`, and `Extractive` buttons explaining response format with bilingual (EN/IT) examples.
- **Documentation**: Complete `CHANGELOG.md` (`v2.0.0` → `v2.21.0`) and *What's New* highlights in `README.md` / `README.it.md`.

## [v2.20.0] — 2026-12-18
### Added
- **Local CPU ONNX FastEmbed Enabled by Default**: Bundles `fastembed` (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, 384-dim) in the Docker image with persistent model caching (`FASTEMBED_CACHE_PATH=/app/data/fastembed_cache`).

## [v2.19.3] — 2026-12-18
### Fixed
- Broke circular import between `engramvault.search.embeddings` and `engramvault.knowledge.taxonomy` via lazy cluster loading + standalone subprocess regression test.

## [v2.19.2] — 2026-12-18
### Changed
- **Eliminated all Grade-E Functions (#30, #31, #32)**: Decomposed `detect_contradiction`, `build_agent_search_response`, `HybridSearcher.search_vector`, `parse_gemini`, `detect_provider`, `parse_claude`, `SettingsManager.fetch_live_models`, and `JevSystemOneEngine.get_config`.
- **CI Complexity Gate**: Enforced `ruff check engramvault/ --select C901 --config "lint.mccabe.max-complexity=29"` in GitHub Actions (0 Grade-E/F functions across 495 blocks; global average CC 5.51 B).

## [v2.19.1] — 2026-12-18
### Changed
- **Eliminated all Grade-F Monoliths (#28, #29)**: Decomposed `QueryPlanner.execute_synthetic` (68 → 11), `ContextRepository.build_agent_context` (57 → 6), and `KnowledgeEnricher.run_batch` (55 → 10) into focused private helpers.

## [v2.19.0] — 2026-12-18
### Added
- **Curation Review Queue UI**: Dedicated sub-view in Knowledge tab with live counter badge, type filters (`conflict`, `stale_decision`, `low_confidence`), and one-click resolution actions.
- **HTTP Security Headers & XSS Hardening**: Added `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and `Permissions-Policy` middleware; added `safeHref()` / `safeDomId()` and required `DOMPurify` before `marked.parse`.
- **Dynamic PWA Service Worker Version**: Injects `UI_VERSION` into `CACHE_NAME` with `Cache-Control: no-cache`.
- **CI & Hygiene**: Added `ruff` critical lint checks in CI, converted 20 blocking `async def` curation routes to `def`, and removed stale `requirements.lock` / `uv.lock`.

## [v2.18.0] — 2026-12-18
### Added
- **Local Retrieval Benchmark (#26)**: `engramvault/search/eval.py` and `scripts/eval_retrieval.py` computing Recall@5, Recall@10, MRR, and p50/p95 latency across BM25, Vector, and Hybrid RRF.
- **Curation Review Queue API (#26)**: Auth-protected `GET /api/curation/review-queue` aggregating unresolved conflicts, stale `EVALUATING` decisions, and low-confidence statements.
- **Configurable Taxonomy Profile (#24)**: Externalized personal keywords, stop-words, and concept clusters into `engramvault/knowledge/taxonomy.py` (`data/taxonomy.json` / `ENGRAMVAULT_TAXONOMY_PATH`) + `examples/taxonomy.homelab-audio.json`.
### Changed
- **Unified HTTP Client (#25)**: Replaced all `urllib.request` calls across `engramvault/` with `httpx`, moved Gemini model listing key to `x-goog-api-key` header, and converted blocking routes in `web/app.py` to `def`.

## [v2.17.0] — 2026-12-18
### Added
- **Secrets Encryption at Rest (#22)**: Authenticated Fernet encryption (`enc:v1:`) for `api_key:*`, `jev_api_key`, `security_api_token`, and `security_signing_secret` using `ENGRAMVAULT_MASTER_KEY` or an external `0600` `.engramvault.key` file outside `vault.db`, with transparent legacy migration and `backup_to(strip_secrets=True)`.
- **Versioned SQLite Migrations (#23)**: Zero-dependency transactional migration runner via `PRAGMA user_version` with atomic rollback.

## [v2.16.1] — 2026-12-18
### Fixed
- **MCP Streamable HTTP (#18)**: `GET /mcp` with `Accept: text/event-stream` now returns `405 Method Not Allowed` (`Allow: POST`) per spec, fixing Antigravity CLI (`agy`) disconnects.
- **Vector Search Pre-Filtering & Cache Invalidation (#19)**: Pre-filtered `provider` and `candidate_ids` before `np.argpartition` and added cross-process cache invalidation via `PRAGMA data_version` + file/WAL signature.
- **Docker Consolidation (#20)**: Removed obsolete `deploy/Dockerfile` and aligned `deploy/docker-compose.yml` with the hardened root `Dockerfile`.
### Added
- **Batch Embeddings (#21)**: Added `embed_batch()` / `embed_batch_to_blobs()` (FastEmbed, OpenAI/Ollama, Gemini `batchEmbedContents`) in ingest and reindex pipelines.

## [v2.16.0] — 2026-11-15
### Added
- FTS5 pre-filter for contradiction & semantic dedup (#14).
- Head + Tail + high-signal middle context windowing in `KnowledgeEnricher` (#15).
- Atomic online SQLite backups via `VACUUM INTO` with rotation (#16).
- Transactional entity alias resolution and merge in Knowledge Graph (#17).

## [v2.15.3] — 2026-11-15
### Fixed
- Upsert conversations in-place by `(provider, external_ref)` during incremental sync (#12).
- Hardened regex knowledge extractor against noisy/malformed inputs (#13).

## [v2.15.2] — 2026-11-15
### Fixed
- Added epoch-based vector cache invalidation and updated PWA service-worker precache list.

## [v2.15.1] — 2026-11-15
### Changed
- Modularized `index.html` (#6), `mcp_server.py` (#8), `components.css` (#9), and `jev.py` (#10).

## [v2.15.0] — 2026-11-15
### Added
- Split `Database` god-class into focused domain repositories (`db/repositories/`) (#7).
- Semantic deduplication engine for statements and decisions (#11).

## [v2.14.0] — 2026-11-04
### Fixed
- Dedicated `/health` endpoint, Zip Slip archive sanitization, Web UI mutation auth hardening, and SQL query index optimizations (#1–#5).
- Aligned `numpy>=1.24.0` constraint in `requirements.txt`.

## [v2.13.1] — 2026-10-19
### Added
- Context-aware category and semantic filtering for `/api/v1/agent/context` (#35).

## [v2.13.0] — 2026-10-19
### Added
- User profile `/context` endpoint for <50ms agent prompt injection (#33).
- Contradiction detection engine (`CONTRADICTION` vs `SUPERSEDES`) (#34).

## [v2.12.7] — 2026-10-15
### Changed
- Sanitized internal homelab IPs and private endpoints across CLI, docs, and tests.

## [v2.12.6] — 2026-10-07
### Added
- Sensitive workspace exclusion with sentinel files and ignore patterns for Antigravity and Claude Code sync.

## [v2.12.5] — 2026-10-07
### Added
- Edge-case tests for enricher timeouts, Unicode surrogates, and `.env` decoupling.

## [v2.12.4] — 2026-10-07
### Fixed
- Graceful handling of malformed LLM JSON in enricher, `DecisionRecord` kwargs fix, and UI error banner.

## [v2.12.3] — 2026-10-01
### Changed
- Removed private docs/screenshots and generalized `docker-compose.yml` and systemd service files.

## [v2.12.2] — 2026-10-01
### Added
- Complete bilingual documentation (EN/IT) across `README`, `ARCHITECTURE`, `CONTRIBUTING`, and `SECURITY`.

## [v2.12.0 – v2.12.1] — 2026-10-01
### Changed
- Completed rebranding from `memoria_ai_anti` / Memoria AI to **EngramVault** across sync scripts, files, and references.

## [v2.11.0] — 2026-09-30
### Added
- Renamed Python package to `engramvault` and added open-source community files (`LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, GitHub Actions CI).

## [v2.10.0] — 2026-09-30
### Changed
- Replaced Unicode emojis with a lightweight vector SVG icon sprite across the Web UI.

## [v2.9.3] — 2026-09-27
### Added
- Resilient Jev System 1 local CPU engine (`llama.cpp`), prefix caching, configurable timeout (default 12s), single-dict unwrap, and streamlined prompt schema.

## [v2.9.2] — 2026-09-27
### Changed
- Consolidated redundant categories into canonical domains (`homelab_infra`, `hardware_pc`).

## [v2.9.1] — 2026-09-27
### Added
- Web API security lockdown, non-blocking ingest, and strict Pydantic enum validation (#32).

## [v2.9.0] — 2026-09-27
### Added
- Knowledge Graph relations table (`relations`) and multi-hop graph traversal (#30).

## [v2.8.0] — 2026-09-27
### Added
- Entity re-clustering and open-world dynamic category auto-discovery (#31).

## [v2.7.0] — 2026-09-27
### Added
- Dynamic category loading (`GET /api/categories`) and `project` category support.

## [v2.6.0] — 2026-09-27
### Added
- Decisions server-side search, status filter, timeline deletion, and pagination (#29).

## [v2.5.0 – v2.5.1] — 2026-09-26
### Added
- Vault server-side full-text search, pagination, and conversation deletion (#28), plus UI deletion bugfix.

## [v2.4.0] — 2026-09-26
### Added
- Progressive Web App (PWA) support, Web Share Target, and offline shell caching (#27).

## [v2.3.0] — 2026-09-26
### Added
- Security hardening, non-blocking async endpoints, unenriched conversation tracker, and viewport layout fix.

## [v2.2.0] — 2026-09-25
### Changed
- Completed 26/26 code review hardening items: modular FastAPI `APIRouter`s, `QueryRouter`, FTS5 knowledge tables (`statements_fts`, `decisions_fts`), and pure `pytest` suite (#26).

## [v2.1.0] — 2026-09-25
### Added
- Code review hardening: PBKDF2 salted auth, SQLite thread-local WAL pool, ISO-8601 UTC timestamps, and non-root Docker container (#22–#25).

## [v2.0.0 – v2.0.1] — 2026-09-25
### Added
- Major UI/UX overhaul with collapsible left sidebar, 4 KPI cards, split-view Master/Detail conversation vault, and footer banner (#21).
- Rebranded display title to **Engram AI — AI Memory Vault**.
