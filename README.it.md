# EngramVault — AI Memory Vault (`engramvault.net` · `engramvault.dev`) — v3.1.0

> **Vault self-hosted e local-first per conversazioni AI, Knowledge Layer epistemico (`Core Memory Blocks` · `FACT` · `DECISION` · `CLAIM`), Motore di ricerca ibrida FTS5 + Vettori e Server MCP 2.0 nativo per Agenti AI.**

[![Versione](https://img.shields.io/badge/EngramVault-v3.1.0-emerald.svg)](https://engramvault.net)
[![REST API](https://img.shields.io/badge/REST_API-v1-teal.svg)](#agent-api--server-mcp-20-nativo)
[![MCP Ready](https://img.shields.io/badge/MCP-2.0-indigo.svg)](#agent-api--server-mcp-20-nativo)
[![Licenza: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/gaskb/engramvault/actions/workflows/ci.yml/badge.svg)](https://github.com/gaskb/engramvault/actions)

[🇬🇧 English](README.md) · **Italiano** · [🏗️ Architettura](ARCHITECTURE.it.md) · [🔐 Sicurezza](SECURITY.it.md) · [📊 Benchmark](benchmarks/README.md) · [📜 Changelog Completo](CHANGELOG.md)

---

## ✨ Novità Recenti (`v2.25` → `v3.1.0`)

- **Hardening Sicurezza, Cache Vettoriali & Contesto Mirato (`v3.1.0`, #83–#85)**: Aggiunto rate limiting per IP (`429` + `Retry-After`) su `/api/auth/login` e `/api/auth/bootstrap`, header `Content-Security-Policy` rigoroso (`script-src 'self'`, zero `<script>` / `on*=` inline in tutti i template), blocco di sicurezza su `engramvault restore` con server live (`--force` per forzare) e script Docker `deploy/docker-backup.sh` (#83); aggiunta `KnowledgeVectorCache` condivisa tra ricerca Knowledge Layer e deduplica enrichment, append incrementale vettorizzato dei chunk in `HybridSearcher`, offloading delle route bloccanti sul threadpool FastAPI e `Database.close()` in shutdown (#84); aggiunti filtraggio automatico per query dei Core Memory Blocks (`include_all_blocks` come override), bozze di aggiornamento blocchi zero-LLM (`GET /api/memory-blocks/{label}/draft-updates`, CLI `engramvault draft-block`), controlli CI `mypy` + `scripts/check_frontend.mjs` + `fastembed-smoke` reale e decisione architetturale esplicita su Jev/regex in `ARCHITECTURE.it.md` (#85).

- **Bugfix Affidabilità & Integrità Post-v3.0 (`v3.0.1`, #80–#82)**: Gestite le risposte `partial_conflict` nei syncer remoti `AntigravitySyncer` e `ClaudeCodeSyncer` (eliminando il loop infinito di re-upload con token scoped `memory:write`) e ri-accodate le conversazioni aggiornate incrementalmente per il batch enrichment tramite `enriched_message_count` + `json_extract` (#80); protetti di default i record `USER_CONFIRMED` e manuali durante `--rebuild` (con flag esplicito `--wipe-all`), propagata la rinomina entità su `statements`, FTS5 ed embedding con `409 Conflict` sui duplicati e registrati eventi di audit in `verification_events` su `update_block` via REST e MCP (#81); corretta la cache PWA Service Worker per gli asset versionati `?v=`, abilitati gli header HTTPS da reverse proxy (`--proxy-headers` / `ENGRAMVAULT_FORWARDED_ALLOW_IPS`) per cookie `Secure` e URL `https://` dietro Nginx/Caddy/Traefik, risolte le regressioni CLI su `enrich --provider` e `reindex` e riallineati `ARCHITECTURE.it.md` e filtri modelli Gemini (#82).
- **EngramVault `v3.0.0` Major Release (#56, #78, #79)**: Rimossi gli 11 alias MCP deprecati `memoria_*` (restano esclusivamente gli 11 tool canonici `engramvault_*` con frecce Unicode pulite), rimossa la tabella SQLite legacy `relations` (`v10`), eliminati i CSS tema inutilizzati, aggiunti cache-busting `?v={{ ui_version }}` e Service Worker `v3.0.0`, aggiornati `ARCHITECTURE.it.md` / `SECURITY.it.md` / `docker-compose.yml`, reso `scripts/eval_retrieval.py` eseguibile subito su `benchmarks/retrieval_golden.json` e arricchito il Dataset Demo con Core Memory Blocks e relazioni del grafo.
- **Web UI, Restore Verificato & CLI Ops (`v2.29.4`, #76–#77)**: Corretti switch lingua EN ↔ IT e tutte le 29 chiavi i18n mancanti, gestione errori HTTP, Logout Web UI, rinnovo cookie al cambio password, copia clipboard su LAN HTTP, drag-and-drop Ingest, accessibilità modali e config MCP `"engramvault"`; aggiunti `engramvault restore` (con `PRAGMA integrity_check`, snapshot pre-ripristino e diagnostica master key), `engramvault reindex`, card Backup Online in Impostazioni Admin, DB lazy + `--api-token` su sync remoto, `enrich` via `SettingsManager`, `fastembed` in `pyproject.toml`, Dockerfile snello senza `pytest` (`start-period=60s`) e template systemd/macOS con Bearer token.
- **Grafo, Retrieval & Append Incrementale (`v2.29.3`, #54, #74–#75)**: Corretti `stats.relations` sul grafo unificato, pulizia orfani (`object_entity_id`), deduplica `merge_entities()` con priorità agli stati verificati, embedding obsoleti, guardie `WHEN` sui trigger FTS5 (`v8`) e conteggi Knowledge Layer in `/api/embeddings/status`; deduplicato il batch enrichment, allineato `/context` alle keyword di `taxonomy.py`, iniettati i Core Memory Blocks con budget in token in `/ask`, corretti i filtri `structured` e le chiavi del reranker Jev; aggiunti `source_excerpt` immutabile (`v9`), append incrementale senza riscrittura del prefisso, provenienza `keep_msg_by_seq` e report per-conversazione dei conflitti `append_only`.
- **Affidabilità Core Engine (`v2.29.2`, #71–#73)**: Risolto il cold-start FastEmbed sul Knowledge Layer, unificato un solo `EmbeddingEngine` condiviso fuori dai lock SQLite, rese effettive le variabili `ENGRAMVAULT_LLM_*` senza falso default Ollama, evitato il flag `enriched` su errori LLM transitori, fermato il loop `.err.txt` del watcher, rispettata `#65` e i nomi file in `/api/ingest`, e rafforzati adapter Gemini/Claude Code/ChatGPT e syncer.
- **Hardening Sicurezza & Integrità Epistemica (`v2.29.1`, #68–#70)**: Applicato scope `memory:curate` e audit `verification_events` su `forget_fact` e `update_block` (REST + MCP); eliminati Stored/DOM XSS su temi custom, Impostazioni Admin e azioni UI delegate; estesa la protezione anti zip-bomb agli adapter ChatGPT/Claude/Gemini e chiusi i leak `.no-vault` nei syncer Antigravity e Claude Code.
- **UI Mobile-First & Allineamento Asset Vendored (`v2.29`, #67)**: Header compatto sticky con menu a cassetto su mobile, barra di navigazione fissa in basso per le 4 viste giornaliere, barre di ricerca/filtri/azioni responsive in tutte le tab, modali scorrevoli touch-friendly (`90dvh`), zero overflow orizzontale su smartphone 375px–430px (Dark & Light) e rigenerazione di `tailwind.css`.
- **Core Memory Blocks & Tool MCP `engramvault_*` (`v2.28`, #37, #66)**: Blocchi di memoria persistenti con budget caratteri esplicito (`/api/memory-blocks`, vista Core Memory in UI, `engramvault_get_blocks`, `engramvault_update_block`) iniettati in testa a `/context`; tutti gli 11 tool MCP espongono i nomi canonici `engramvault_*` mantenendo `memoria_*` come alias `[DEPRECATED]`.
- **Grafo Unificato & Ricerca Semantica sul Knowledge Layer (`v2.27`, #36, #64)**: Le relazioni sono unificate dentro `statements` (`object_entity_id`) con stato di verifica e storico SCD Type 2, affiancate da `engramvault_forget_fact` / `POST /api/v1/agent/forget` per l'invalidazione non distruttiva; `statements` e `decisions` salvano vettori FastEmbed per ricerca ibrida FTS5 + Vettori (RRF), deduplica cross-lingua e backfill in reindex.
- **Igiene Semantica & Estrazione Selettiva (`v2.26`, #61–#63, #65)**: `/context` con `query` restituisce solo fatti/decisioni pertinenti senza backfill casuale; le regex euristiche sono saltate quando è configurato un LLM e finiscono in `PENDING` offline; i vecchi residui dominio-specifici sono stati spostati in `examples/taxonomy.homelab-audio.json`; l'estrazione `CLAIM` via LLM applica filtri rigidi di entity-grounding anti-banalità.
- **Credenziali Scoped, Bootstrap Riservato & Asset Offline (`v2.25`, #51–#53)**: Credenziali agenti revocabili singolarmente (`memory:read`, `memory:write`, `memory:curate`, `admin`), bootstrap iniziale riservato al proprietario, politica esplicita Protetto vs LAN Aperta e Tailwind, Marked e DOMPurify 100% locali.

Consulta **[CHANGELOG.md](CHANGELOG.md)** per lo storico completo delle versioni dalla `v2.0.0`.

---

## 🏗️ Architettura a Due Livelli

Lavorando con più assistenti e agenti AI (**Google Antigravity**, **Claude Code**, **ChatGPT**, **Claude**, **Gemini**, **Ollama**), contesto personale e decisioni tecniche si frammentano in silos isolati.

`EngramVault` unifica tutta la cronologia AI in un singolo database **SQLite (`vault.db`)** organizzato su **due livelli complementari**:

```mermaid
flowchart LR
    subgraph Fonti["Esportazioni AI & Sync Live"]
        A1["ChatGPT / Claude / Gemini JSON"]
        A2["Antigravity & Claude Code JSONL"]
        A3["Drop-Folder Watcher & Markdown"]
    end
    subgraph Vault["EngramVault (SQLite WAL + FTS5 + FastEmbed 384d)"]
        B1["Livello 1: Archivio Conversazioni Immutabile (chunk SHA-256)"]
        B2["Livello 2: Knowledge Layer Epistemico\nCore Blocks · FACT (+ Grafo) · DECISION · CLAIM"]
        B3["Retrieval Ibrido FTS5 + Vettori (RRF) & Sintesi Citata"]
    end
    subgraph Client["Web UI & Agenti AI"]
        C1["Server Nativo MCP 2.0 (/mcp)"]
        C2["REST Agent API (/api/v1/agent/*)"]
        C3["Web UI Responsive & PWA"]
    end
    Fonti --> Vault --> Client
```

### Livello 1 — Archivio Conversazioni Immutabile
- **Trascrizioni Integrali**: Dialoghi e sessioni di agenti deduplicati tramite SHA-256. Nulla viene sovrascritto o scartato silenziosamente.
- **Ricerca Ibrida (`FTS5 BM25` + `FastEmbed ONNX 384d` + `RRF`)**: Include `fastembed` su CPU locale (`paraphrase-multilingual-MiniLM-L12-v2`, 384 dim) con cache persistente (`FASTEMBED_CACHE_PATH=/app/data/fastembed_cache`), tracciamento della provenienza del modello, fallback lessicale automatico e reindicizzazione riprendibile in background (`POST /api/embeddings/reindex?background=true`). Supporta anche Ollama, Gemini, OpenAI o vettori nativi zero-dipendenze.

### Livello 2 — Knowledge Layer Epistemico
A differenza dei sistemi RAG tradizionali che si fidano ciecamente dei riassunti generati dagli LLM, EngramVault separa il **tipo epistemico** dallo **stato di verifica**:

- **Core Memory Blocks**: Riepiloghi persistenti in Markdown con budget caratteri esplicito (es. `core_profile`, `homelab_topology`, `active_projects`), iniettati sempre in testa a `/context` in `< 50ms`.
- **`FACT` (con Grafo Unificato & SCD Type 2)**: Fatti verificati e relazioni dirette tipizzate (`runs_on`, `connected_to`, `depends_on`, `uses`, `part_of`, `installed_on`, …) memorizzati nell'unica tabella `statements` (`object_entity_id`) con validità temporale (`valid_from`, `valid_until`, `is_current`, `supersedes_id`), attraversamento BFS a 1–2 hop e invalidazione non distruttiva (`forget`).
- **`DECISION`**: Scelte architetturali, tecniche o di tooling esplicite (`ADOPTED`, `EVALUATING`, `ABANDONED`) con motivazione e provenienza.
- **`CLAIM`**: Osservazioni tecniche selettive estratte da LLM, ancorate a entità note e filtrate contro le banalità.
- **Flusso di Verifica Indipendente**: Ogni statement o decisione ha un proprio `verification_status` (`USER_CONFIRMED`, `SOURCE_VERIFIED`, `AUTHORIZED_AGENT`, `PENDING`, `DISPUTED`, `REJECTED`). Solo i record attivi e fidati alimentano la memoria verificata; le proposte degli agenti e i casi ambigui passano dalla **Review Queue** per la revisione umana tracciabile.
- **Retrieval Ibrido sul Knowledge Layer & Sintesi Citata**: Sia `statements` che `decisions` salvano vettori FastEmbed accanto agli indici FTS5 per ricerca cross-lingua IT/EN e deduplica semantica. La sintesi (`ENGRAMVAULT_SYNTHESIS_CONTEXT_TOKENS`, default `8192`) allega citazioni esplicite ai record e link alle conversazioni sorgente, con router rapido System 1 opzionale (TypeSafe Jev / OpenRouter) e fallback locale automatico.

Per dettagli interni, migrazioni dello schema e risultati misurati consulta **[ARCHITECTURE.it.md](ARCHITECTURE.it.md)** e **[benchmarks/README.md](benchmarks/README.md)**.

---

## 🚀 Avvio Rapido in 60 Secondi

```bash
docker run -d --name engramvault \
  -p 5006:8080 \
  -v engramvault_data:/app/data \
  gaskb/engramvault:v3.1.0
```

1. **Bootstrap Sicuro al Primo Avvio**: Su un nuovo vault, leggi il token monouso generato nel volume host:
   ```bash
   docker exec engramvault cat /app/data/vault.db.bootstrap
   ```
   Apri **`http://localhost:5006`**, inserisci il token di bootstrap, imposta una password amministratore (almeno 12 caratteri) e scegli **Protetto** (predefinito) oppure **LAN aperta** per Agent REST/MCP.
2. **Popola il Vault**: Usa il **Wizard Quickstart** per importare un export di ChatGPT/Claude/Gemini/Antigravity, oppure clicca su **Carica Dataset Demo** per provare subito Ricerca Ibrida, Core Memory Blocks, Fatti, Decisioni e Relazioni.
3. **Collega i tuoi Agenti AI via MCP 2.0**: Crea una credenziale scoped in **Impostazioni → Sicurezza**, poi configura **Google Antigravity**, **Claude Code**, **Claude Desktop** o **Cursor**:
   ```json
   {
     "mcpServers": {
       "engramvault": {
         "serverUrl": "http://localhost:5006/mcp",
         "headers": {
           "Authorization": "Bearer <TUO_TOKEN_SCOPED>"
         }
       }
     }
   }
   ```

---

## 🤖 Agent API & Server MCP 2.0 Nativo

Tutti gli 11 tool MCP usano esclusivamente i nomi canonici `engramvault_*` (i vecchi alias `memoria_*` sono stati rimossi nella `v3.0.0`).

| Tool MCP Canonico | Endpoint REST (`v1`) | Descrizione |
|---|---|---|
| `engramvault_get_context` | `GET\|POST /api/v1/agent/context` | Contesto sessione in `< 50ms`: Core Memory Blocks globali e filtrati per query (`include_all_blocks` override) + `FACT` e `DECISION` verificati. |
| `engramvault_get_blocks` | `GET /api/memory-blocks` | Elenca i Core Memory Blocks attivi (con `GET /api/memory-blocks/{label}/draft-updates` e CLI `engramvault draft-block` per bozze zero-LLM). |
| `engramvault_update_block` | `PATCH /api/memory-blocks/{label}` | Aggiorna un Core Memory Block esistente rispettando il budget caratteri (`POST /api/memory-blocks` per crearne uno). |
| `engramvault_search` | `GET /api/v1/agent/search?q=...` | Ricerca ibrida FTS5 + Vettori (RRF) su `FACT`, `CLAIM`, `DECISION`, relazioni del grafo e chunk di conversazioni. |
| `engramvault_ask` | `POST /api/v1/agent/ask` | Sintesi multi-hop basata sulle evidenze: fatti verificati, topologia del grafo, decisioni ed estratti con citazioni. |
| `engramvault_get_conversation` | `GET /api/v1/agent/conversation/{id}` | Recupera la trascrizione cronologica completa di una conversazione tramite `conversation_id`. |
| `engramvault_get_entity_graph` | `GET /api/v1/agent/graph/{entity}` | Attraversa gli archi uscenti ed entranti nel Knowledge Graph (1–2 hop) per un'entità. |
| `engramvault_remember_fact` | `POST /api/v1/agent/remember` | Propone un `FACT` o `CLAIM` nel Knowledge Layer (inviato in Review Queue se non autorizzato). |
| `engramvault_forget_fact` | `POST /api/v1/agent/forget` | Invalida in modo non distruttivo (`is_current=0`, `valid_until=now`) un fatto obsoleto per ID o `(subject, predicate)`. |
| `engramvault_remember_decision` | `POST /api/v1/agent/remember` | Registra o propone una `DECISION` tecnica/architetturale (`ADOPTED`, `EVALUATING`, `ABANDONED`). |
| `engramvault_remember_relation` | `POST /api/v1/agent/relation` | Collega due entità con un arco diretto tipizzato (`from_entity`, `relation_type`, `to_entity`) nel grafo unificato. |

---

## 🎨 Web UI, Curation Studio & PWA Mobile (`gaskb-style` M3)

- **6 Viste Integrate**:
  1. **Ask & Search**: Barra di ricerca universale (`⌘K`), card KPI, 4 modalità (`Auto`, `Sintetica`, `Strutturata`, `Estrattiva`) con tooltip ed esempi, e risposte Markdown citate.
  2. **Fatti & Entità**: Sotto-viste per **Entità & Fatti**, **Relazioni Knowledge Graph**, **Review Queue** (approva/rifiuta/modifica anche in blocco) e **Core Memory**.
  3. **Decisioni & Timeline**: Registro decisioni filtrabile affiancato dalla timeline temporale SCD Type 2.
  4. **Vault Conversazioni**: Vista Master/Detail con filtri per provider e modale a tutto schermo.
  5. **Importa & Arricchisci**: Upload streaming drag-and-drop, scansione drop-folder, stato live del Batch Enrich LLM e reindicizzazione embedding.
  6. **Admin & Impostazioni**: Configurazione multi-provider LLM (Ollama, OpenRouter, Gemini, Anthropic, OpenAI, DeepSeek, Grok), router System 1 Jev opzionale e gestione Sicurezza/Credenziali Scoped.
- **Mobile-Friendly & PWA Installabile**: Header compatto sticky con menu a cassetto + barra di navigazione fissa in basso per le 4 viste principali su mobile (`< 768px`), controlli touch-friendly, modali scorrevoli, **Web Share Target** Android e shell offline.
- **Temi & i18n**: 5 palette Material 3 (`Emerald`, `Amber`, `Indigo`, `Ruby`, `Slate`) in modalità Dark & Light + **Custom Theme Studio** (export/import JSON), interfaccia bilingue **EN / IT** (`engramvault/i18n/locales/*.json`) e **asset 100% locali offline** (Tailwind CSS, Marked, DOMPurify, icone SVG pure).

---

## 🔐 Sicurezza, Credenziali Scoped & Privacy

- **100% Local-First**: Gira interamente nella tua LAN con SQLite locale ed embedding ONNX su CPU locale. Le chiamate a LLM esterni sono sempre facoltative.
- **Credenziali Scoped Revocabili**: Gestisci token Bearer a privilegi minimi in **Impostazioni → Sicurezza** (`POST/GET /api/security/credentials`, `DELETE /api/security/credentials/{id}`):
  - `memory:read` — Ricerca, `/context`, `/ask`, grafo e lettura conversazioni via REST/MCP.
  - `memory:write` — Proposte agenti (`remember`, `relation`) e sync/upload `append_only`.
  - `memory:curate` — Approvazioni, modifiche ed eliminazioni dalla Review Queue, `forget_fact` e `update_block`.
  - `admin` — Configurazione sicurezza, ciclo di vita credenziali e impostazioni provider.
- **Segreti Cifrati & Hardening Input**: Chiavi API e token sono cifrati con Fernet in SQLite (`ENGRAMVAULT_MASTER_KEY` o file `.engramvault.key` `0600`); gli upload applicano allowlist di estensioni e limiti streaming (`ENGRAMVAULT_MAX_UPLOAD_MB`); tutto il Markdown renderizzato è sanitizzato con DOMPurify; le credenziali in query string sono rifiutate.
- **Esclusione Workspace Sensibili**: Inserisci un file sentinella `.no-vault`, `.no-engramvault` o `.engramvaultignore` in qualsiasi repo riservato (o configura `ENGRAMVAULT_SYNC_EXCLUDE` / `~/.engramvault/sync_ignore.txt`) per escluderlo dai syncer Antigravity e Claude Code.

Consulta **[SECURITY.it.md](SECURITY.it.md)** per l'architettura di sicurezza completa e le note di migrazione.

---

## ⚙️ Variabili d'Ambiente

Tutte le variabili usano il prefisso `ENGRAMVAULT_` (i prefissi legacy `MEMORIA_` restano supportati come fallback):

```env
ENGRAMVAULT_DEFAULT_LANG=en                 # en | it
ENGRAMVAULT_DEFAULT_THEME=emerald           # emerald | amber | indigo | ruby | slate
ENGRAMVAULT_EMBEDDING_BACKEND=auto          # auto | fastembed | api | gemini | ollama | native
ENGRAMVAULT_SYNTHESIS_CONTEXT_TOKENS=8192   # 1024..32768 (budget contesto sintesi)
ENGRAMVAULT_WEB_PASSWORD=                   # Password admin Web UI opzionale (salta il file bootstrap)
ENGRAMVAULT_API_TOKEN=                      # Token Bearer globale legacy opzionale
ENGRAMVAULT_TRUSTED_WRITE_TOKEN=            # Token scrittura fidata opzionale (X-EngramVault-Trusted-Write-Token)
ENGRAMVAULT_MASTER_KEY=                     # Chiave Fernet opzionale per segreti cifrati at-rest
ENGRAMVAULT_MAX_UPLOAD_MB=100               # Limite massimo upload streaming
ENGRAMVAULT_LLM_PROVIDER=                   # Opzionale: ollama | openrouter | gemini | anthropic | openai | deepseek | grok
ENGRAMVAULT_JEV_ENABLED=false               # Router System 1 Jev opzionale (true | false)
ENGRAMVAULT_JEV_MODEL=typesafe/jev-1.13     # ID modello Jev
ENGRAMVAULT_JEV_TIMEOUT=12.0                # Timeout (s) prima del fallback euristico locale
ENGRAMVAULT_PROXY_HEADERS=true              # Accetta X-Forwarded-Proto/For da reverse proxy fidati
ENGRAMVAULT_FORWARDED_ALLOW_IPS=127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
ENGRAMVAULT_AUTH_RATE_LIMIT_MAX=10          # Tentativi auth falliti max per IP prima del blocco
ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC=300  # Finestra mobile rate limit auth (secondi)
ENGRAMVAULT_AUTH_LOCKOUT_SEC=300            # Durata del blocco temporaneo dopo soglia (secondi)
```

---

## 🧪 Sviluppo, Build Frontend & Test

```bash
# Esegui la suite di test Python e il type-check statico
pytest
mypy engramvault/

# Rigenera gli asset frontend offline versionati e verifica JS/CSP/SW/i18n
cd frontend && npm ci && npm run build && node ../scripts/check_frontend.mjs

# Esegui il benchmark bilingue riproducibile di retrieval
python scripts/eval_retrieval.py
```

---

## 📄 Licenza & Supporto

Rilasciato sotto licenza **MIT**. Consulta [LICENSE](LICENSE) per tutti i dettagli.

*EngramVault è gratuito e open source. Se ti è utile, sentiti libero di [offrirmi un caffè su Ko-fi ☕](https://ko-fi.com/gaskb).*
