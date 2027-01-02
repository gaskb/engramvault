# EngramVault — AI Memory Vault (`engramvault.net` · `engramvault.dev`) — v3.1.0

> **Self-hosted, local-first AI Conversation Vault, Epistemic Knowledge Layer (`Core Memory Blocks` · `FACT` · `DECISION` · `CLAIM`), Hybrid FTS5 + Vector Search Engine, and Native MCP 2.0 Server for AI Agents.**

[![Version](https://img.shields.io/badge/EngramVault-v3.1.0-emerald.svg)](https://engramvault.net)
[![REST API](https://img.shields.io/badge/REST_API-v1-teal.svg)](#agent-api--native-mcp-20-server)
[![MCP Ready](https://img.shields.io/badge/MCP-2.0-indigo.svg)](#agent-api--native-mcp-20-server)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/gaskb/engramvault/actions/workflows/ci.yml/badge.svg)](https://github.com/gaskb/engramvault/actions)

**English** · [🇮🇹 Italiano](README.it.md) · [🏗️ Architecture](ARCHITECTURE.md) · [🔐 Security](SECURITY.md) · [📊 Benchmarks](benchmarks/README.md) · [📜 Full Changelog](CHANGELOG.md)

---

## ✨ What's New (`v2.25` → `v3.1.0`)

- **Security Hardening, Vector Caching & Smart Context (`v3.1.0`, #83–#85)**: Added per-IP sliding-window auth rate limiting (`429` + `Retry-After`) on `/api/auth/login` and `/api/auth/bootstrap`, strict `Content-Security-Policy` (`script-src 'self'`, zero inline `<script>` / `on*=` handlers across all templates), live-server lock guard on `engramvault restore` (`--force` override), and Docker backup script `deploy/docker-backup.sh` (#83); added shared NumPy `KnowledgeVectorCache` for Knowledge Layer search & enrichment dedup, vectorized/incremental chunk matrix appends in `HybridSearcher`, threadpool offloading for blocking routes, and `Database.close()` lifecycle cleanup (#84); added query-scoped Core Memory Block filtering (`include_all_blocks` override), zero-LLM block update drafter (`GET /api/memory-blocks/{label}/draft-updates`, CLI `engramvault draft-block`), full `mypy` + `scripts/check_frontend.mjs` + cached real `fastembed-smoke` CI checks, and explicit Jev/regex architectural decisions in `ARCHITECTURE.md` (#85).

- **Post-v3.0 Reliability & Integrity Bugfixes (`v3.0.1`, #80–#82)**: Handled `partial_conflict` responses in remote `AntigravitySyncer` and `ClaudeCodeSyncer` batches (preventing infinite re-upload loops under scoped `memory:write` tokens) and re-queued incrementally appended conversations for batch enrichment via `enriched_message_count` + `json_extract` (#80); protected `USER_CONFIRMED` and manual knowledge by default on `--rebuild` (adding explicit `--wipe-all` opt-in), propagated entity renames to `statements`, FTS5, and embeddings with `409 Conflict` on duplicates, and wrote `verification_events` audit entries on `update_block` via REST and MCP (#81); fixed PWA Service Worker caching for versioned `?v=` static assets, enabled reverse-proxy HTTPS header support (`--proxy-headers` / `ENGRAMVAULT_FORWARDED_ALLOW_IPS`) so `Secure` cookies and `https://` URLs work behind Nginx/Caddy/Traefik, fixed CLI `enrich --provider` credentials and `reindex` output counters, and aligned `ARCHITECTURE.md` FastEmbed model and Gemini model filters (#82).
- **EngramVault `v3.0.0` Major Release (#56, #78, #79)**: Clean breaking cut dropping the 11 deprecated `memoria_*` MCP aliases (exposing exclusively the 11 canonical `engramvault_*` tools with clean Unicode Markdown arrows), dropping the legacy empty `relations` table (`v10`), deleting dead theme CSS files, adding `?v={{ ui_version }}` static asset cache-busting and `v3.0.0` Service Worker, updating `ARCHITECTURE.md` / `SECURITY.md` / `docker-compose.yml`, making `scripts/eval_retrieval.py` work out-of-the-box, and seeding Core Memory Blocks + Graph Relations in the Demo Dataset.
- **Web UI Polish, Verified Restore & CLI Ops (`v2.29.4`, #76–#77)**: Fixed live EN ↔ IT switching and all 29 missing i18n keys, consistent HTTP error handling, Web UI Logout, seamless cookie refresh on password rotation, HTTP-LAN clipboard fallback, real Ingest drag-and-drop, modal accessibility, and `"engramvault"` MCP onboarding config; added `engramvault restore` (with `PRAGMA integrity_check`, pre-restore safety snapshot, and master-key diagnostics), `engramvault reindex`, Admin Settings Online Backups UI, lazy local DB init + `--api-token` for remote sync, `SettingsManager`-backed `enrich`, `fastembed` in `pyproject.toml`, leaner production Dockerfile (no `pytest`, 60s healthcheck start-period), and sanitized systemd/macOS sync templates.
- **Knowledge Graph, Retrieval & Incremental Append (`v2.29.3`, #54, #74–#75)**: Fixed unified `stats.relations`, orphan cleanup (`object_entity_id`), verification-aware `merge_entities()` dedup, stale knowledge embeddings, FTS5 `WHEN` trigger guards (`v8`), and `/api/embeddings/status` knowledge counts; deduplicated batch enrichment, aligned `/context` category filtering with taxonomy keywords, injected Core Memory Blocks and token-based budgeting into `/ask`, fixed `structured` filtering and Jev reranker keys; added immutable `source_excerpt` (`v9`), incremental prefix-preserving conversation append, `keep_msg_by_seq` dedup provenance, and per-conversation `append_only` batch conflict reporting.
- **Core Engine Reliability (`v2.29.2`, #71–#73)**: Fixed FastEmbed cold-start Knowledge Layer vector search, unified onto a single shared `EmbeddingEngine` outside SQLite write locks, honored `ENGRAMVAULT_LLM_*` env vars without false default Ollama on clean containers, stopped transient LLM errors from marking chats enriched, fixed the watcher `.err.txt` loop, respected `#65` and upload filenames in `/api/ingest`, and hardened Gemini/Claude Code/ChatGPT adapters and syncers.
- **Security & Epistemic Hardening (`v2.29.1`, #68–#70)**: Enforced `memory:curate` scope and `verification_events` auditing on `forget_fact` and `update_block` (REST + MCP); eliminated Stored/DOM XSS across custom themes, Admin Settings, and delegated UI actions; added bounded zip-bomb checks to ChatGPT/Claude/Gemini adapters and fixed `.no-vault` privacy leaks in Antigravity and Claude Code syncers.
- **Mobile-First Responsive UI & Vendored Asset Sync (`v2.29`, #67)**: Compact sticky mobile header with collapsible drawer, fixed bottom navigation bar for the 4 daily views, responsive search/filter/action bars across all tabs, scrollable touch-friendly modals (`90dvh`), zero horizontal overflow on 375px–430px viewports (Dark & Light), and rebuilt vendored `tailwind.css`.
- **Core Memory Blocks & Canonical `engramvault_*` MCP Tools (`v2.28`, #37, #66)**: Persistent, budget-bounded Core Memory Blocks (`/api/memory-blocks`, Core Memory UI, `engramvault_get_blocks`, `engramvault_update_block`) always injected at the top of `/context`; all 11 MCP tools expose canonical `engramvault_*` names while retaining `memoria_*` as `[DEPRECATED]` aliases.
- **Unified Knowledge Graph & Semantic Knowledge Layer (`v2.27`, #36, #64)**: Relations are unified inside `statements` (`object_entity_id`) with verification status and SCD Type 2 history, paired with `engramvault_forget_fact` / `POST /api/v1/agent/forget` for non-destructive invalidation; `statements` and `decisions` persist FastEmbed vectors for hybrid FTS5 + Vector (RRF) retrieval, cross-lingual dedup, and reindex backfill.
- **Semantic Hygiene & Selective Extraction (`v2.26`, #61–#63, #65)**: Query-scoped `/context` returns only matching facts/decisions without unrelated backfill; heuristic regex extraction is skipped when an LLM is configured and defaults to `PENDING` offline; legacy domain-specific assumptions moved out of core defaults into `examples/taxonomy.homelab-audio.json`; LLM `CLAIM` extraction enforces strict entity-grounding and anti-banality filtering.
- **Scoped Credentials, Owner-Only Bootstrap & Offline Assets (`v2.25`, #51–#53)**: Individually revocable scoped agent credentials (`memory:read`, `memory:write`, `memory:curate`, `admin`), owner-only first-run bootstrap, explicit Protected vs Open LAN Agent policy, and 100% locally vendored Tailwind, Marked, and DOMPurify.

See **[CHANGELOG.md](CHANGELOG.md)** for the full commit-by-commit release history since `v2.0.0`.

---

## 🏗️ Two-Layer Memory Architecture

When working across multiple AI assistants and coding agents (**Google Antigravity**, **Claude Code**, **ChatGPT**, **Claude**, **Gemini**, **Ollama**), personal context and technical decisions fragment across isolated silos.

`EngramVault` unifies your AI history into a single **SQLite (`vault.db`)** database built on **two complementary layers**:

```mermaid
flowchart LR
    subgraph Sources["AI Exports & Live Sync"]
        A1["ChatGPT / Claude / Gemini JSON"]
        A2["Antigravity & Claude Code JSONL"]
        A3["Drop-Folder Watcher & Markdown"]
    end
    subgraph Vault["EngramVault (SQLite WAL + FTS5 + FastEmbed 384d)"]
        B1["Layer 1: Immutable Conversation Archive (SHA-256 chunks)"]
        B2["Layer 2: Epistemic Knowledge Layer\nCore Blocks · FACT (+ Graph) · DECISION · CLAIM"]
        B3["Hybrid FTS5 + Vector (RRF) Retrieval & Grounded Synthesis"]
    end
    subgraph Clients["Web UI & AI Agents"]
        C1["Native MCP 2.0 Server (/mcp)"]
        C2["REST Agent API (/api/v1/agent/*)"]
        C3["Responsive Web UI & PWA"]
    end
    Sources --> Vault --> Clients
```

### Layer 1 — Immutable Conversation Archive
- **Lossless Transcripts**: SHA-256 deduplicated raw conversations and agent transcripts. Nothing is silently overwritten or discarded.
- **Hybrid Search (`FTS5 BM25` + `FastEmbed ONNX 384d` + `RRF`)**: Bundles local CPU `fastembed` (`paraphrase-multilingual-MiniLM-L12-v2`, 384-dim) with persistent cache (`FASTEMBED_CACHE_PATH=/app/data/fastembed_cache`), model-specific embedding provenance, automatic lexical fallback, and resumable background reindexing (`POST /api/embeddings/reindex?background=true`). Also supports Ollama, Gemini, OpenAI, or zero-dependency native embeddings.

### Layer 2 — Epistemic Knowledge Layer
Unlike naive RAG systems that blindly trust LLM summaries, EngramVault separates **epistemic type** from **verification status**:

- **Core Memory Blocks**: Persistent, human- or agent-maintained markdown summaries with explicit character budgets (e.g. `core_profile`, `homelab_topology`, `active_projects`), injected first into `/context` in `< 50ms`.
- **`FACT` (with Unified Knowledge Graph & SCD Type 2)**: Verified statements and typed directed relations (`runs_on`, `connected_to`, `depends_on`, `uses`, `part_of`, `installed_on`, …) stored in a single unified `statements` table (`object_entity_id`) with temporal validity (`valid_from`, `valid_until`, `is_current`, `supersedes_id`), 1–2 hop BFS traversal, and non-destructive invalidation (`forget`).
- **`DECISION`**: Explicit architectural, technical, or tooling choices (`ADOPTED`, `EVALUATING`, `ABANDONED`) with rationale and source provenance.
- **`CLAIM`**: Selective, entity-grounded technical insights extracted by an LLM (filtered against generic trivia).
- **Independent Verification Workflow**: Every statement/decision carries an independent `verification_status` (`USER_CONFIRMED`, `SOURCE_VERIFIED`, `AUTHORIZED_AGENT`, `PENDING`, `DISPUTED`, `REJECTED`). Only active trusted records feed verified memory; agent proposals and ambiguous records route to the **Review Queue** for auditable human curation.
- **Hybrid Knowledge Retrieval & Grounded Synthesis**: Both `statements` and `decisions` store FastEmbed vectors alongside FTS5 indexes for cross-lingual retrieval and semantic deduplication. Grounded synthesis (`ENGRAMVAULT_SYNTHESIS_CONTEXT_TOKENS`, default `8192`) attaches explicit record citations and source conversation links, with optional System 1 fast routing (TypeSafe Jev / OpenRouter) and automatic local fallback.

For deeper internals, schema migrations, and retrieval benchmarks, see **[ARCHITECTURE.md](ARCHITECTURE.md)** and **[benchmarks/README.md](benchmarks/README.md)**.

---

## 🚀 60-Second Quickstart

```bash
docker run -d --name engramvault \
  -p 5006:8080 \
  -v engramvault_data:/app/data \
  gaskb/engramvault:v3.1.0
```

1. **Owner-Only First-Run Bootstrap**: On a brand-new vault, read the one-time setup token from the host volume:
   ```bash
   docker exec engramvault cat /app/data/vault.db.bootstrap
   ```
   Open **`http://localhost:5006`**, enter the bootstrap token, set an administrator password (12+ characters), and choose **Protected** (default) or **Open LAN** for Agent REST/MCP.
2. **Populate Your Vault**: Use the **Quickstart Wizard** to drop a ChatGPT/Claude/Gemini/Antigravity export, or click **Load Demo Dataset** to explore Hybrid Search, Core Memory Blocks, Facts, Decisions, and Graph Relations immediately.
3. **Connect Your AI Agents via MCP 2.0**: Create a scoped credential in **Settings → Security**, then add EngramVault to **Google Antigravity**, **Claude Code**, **Claude Desktop**, or **Cursor**:
   ```json
   {
     "mcpServers": {
       "engramvault": {
         "serverUrl": "http://localhost:5006/mcp",
         "headers": {
           "Authorization": "Bearer <YOUR_SCOPED_TOKEN>"
         }
       }
     }
   }
   ```

---

## 🤖 Agent API & Native MCP 2.0 Server

All 11 MCP tools use exclusively canonical `engramvault_*` names (the legacy `memoria_*` aliases were removed in `v3.0.0`).

| Canonical MCP Tool | REST Endpoint (`v1`) | Description |
|---|---|---|
| `engramvault_get_context` | `GET\|POST /api/v1/agent/context` | Sub-50ms session context injection: global + query-scoped Core Memory Blocks (`include_all_blocks` override) and filtered verified `FACT`s / `DECISION`s. |
| `engramvault_get_blocks` | `GET /api/memory-blocks` | Lists active Core Memory Blocks (plus `GET /api/memory-blocks/{label}/draft-updates` and CLI `engramvault draft-block` for zero-LLM update drafts). |
| `engramvault_update_block` | `PATCH /api/memory-blocks/{label}` | Updates an existing Core Memory Block within its configured character budget (`POST /api/memory-blocks` creates). |
| `engramvault_search` | `GET /api/v1/agent/search?q=...` | Hybrid FTS5 + Vector (RRF) search across `FACT`, `CLAIM`, `DECISION`, graph relations, and conversation chunks. |
| `engramvault_ask` | `POST /api/v1/agent/ask` | Multi-hop grounded synthesis combining verified facts, graph topology, decisions, and archived excerpts with citations. |
| `engramvault_get_conversation` | `GET /api/v1/agent/conversation/{id}` | Retrieves the full chronological transcript of a conversation by `conversation_id`. |
| `engramvault_get_entity_graph` | `GET /api/v1/agent/graph/{entity}` | Traverses 1-hop / 2-hop outgoing and incoming Knowledge Graph edges for an entity. |
| `engramvault_remember_fact` | `POST /api/v1/agent/remember` | Proposes a `FACT` or `CLAIM` into the Knowledge Layer (routed to Review Queue unless authorized). |
| `engramvault_forget_fact` | `POST /api/v1/agent/forget` | Non-destructively invalidates (`is_current=0`, `valid_until=now`) an obsolete fact by ID or `(subject, predicate)`. |
| `engramvault_remember_decision` | `POST /api/v1/agent/remember` | Records or proposes a technical/architectural `DECISION` (`ADOPTED`, `EVALUATING`, `ABANDONED`). |
| `engramvault_remember_relation` | `POST /api/v1/agent/relation` | Links two entities with a typed directed edge (`from_entity`, `relation_type`, `to_entity`) in the unified graph. |

---

## 🎨 Web UI, Curation Studio & Mobile PWA (`gaskb-style` M3)

- **6 Integrated Views**:
  1. **Ask & Search**: Universal search bar (`⌘K`), KPI cards, 4 query modes (`Auto`, `Synthetic`, `Structured`, `Extractive`) with tooltips, and cited Markdown answers.
  2. **Facts & Entities**: Sub-views for **Entities & Facts**, **Knowledge Graph Relations**, **Review Queue** (bulk approve/reject/edit), and **Core Memory** blocks.
  3. **Decisions & Timeline**: Searchable decision registry alongside SCD Type 2 state evolution timeline.
  4. **Conversation Vault**: Master/Detail split-view reader with provider filters and full-screen modal view.
  5. **Ingest & Enrich**: Streaming drag-and-drop uploader, drop-folder scan, live LLM batch enrichment progress, and embedding reindexer.
  6. **Admin & Settings**: Multi-provider LLM config (Ollama, OpenRouter, Gemini, Anthropic, OpenAI, DeepSeek, Grok), optional System 1 Jev router, and Security/Scoped Credentials management.
- **Mobile-Friendly & Installable PWA**: Compact sticky top header with collapsible menu drawer + fixed 4-tab bottom navigation bar on mobile (`< 768px`), touch-friendly controls and scrollable modals, Android **Web Share Target**, and offline shell caching.
- **Themes & i18n**: 5 Material 3 palettes (`Emerald`, `Amber`, `Indigo`, `Ruby`, `Slate`) in Dark & Light modes + **Custom Theme Studio** (JSON export/import), bilingual **EN / IT** interface (`engramvault/i18n/locales/*.json`), and **100% offline vendored assets** (Tailwind CSS, Marked, DOMPurify, pure SVG icons).

---

## 🔐 Security, Scoped Credentials & Privacy

- **100% Local-First**: Runs entirely inside your LAN with local SQLite and local CPU ONNX embeddings. External LLM calls are strictly optional.
- **Scoped Revocable Credentials**: Manage least-privilege Bearer tokens in **Settings → Security** (`POST/GET /api/security/credentials`, `DELETE /api/security/credentials/{id}`):
  - `memory:read` — Search, `/context`, `/ask`, graph & conversation reads via REST/MCP.
  - `memory:write` — Agent proposals (`remember`, `relation`) and `append_only` sync/uploads.
  - `memory:curate` — Review Queue approvals/edits/deletions, `forget_fact`, and `update_block`.
  - `admin` — Security settings, credential lifecycle, and provider configuration.
- **Secrets at Rest & Input Hardening**: Provider API keys and tokens are Fernet-encrypted in SQLite (`ENGRAMVAULT_MASTER_KEY` or `0600` `.engramvault.key`); uploads enforce extension allowlists and streaming size limits (`ENGRAMVAULT_MAX_UPLOAD_MB`); all rendered Markdown is sanitized via DOMPurify; credentials in URL query strings are rejected.
- **Sensitive Workspace Exclusion**: Drop a `.no-vault`, `.no-engramvault`, or `.engramvaultignore` sentinel file in any confidential repo (or configure `ENGRAMVAULT_SYNC_EXCLUDE` / `~/.engramvault/sync_ignore.txt`) to exclude it from Antigravity and Claude Code syncers.

See **[SECURITY.md](SECURITY.md)** for full security architecture and migration notes.

---

## ⚙️ Environment Variables

All settings use the `ENGRAMVAULT_` prefix (legacy `MEMORIA_` variables remain supported as fallback):

```env
ENGRAMVAULT_DEFAULT_LANG=en                 # en | it
ENGRAMVAULT_DEFAULT_THEME=emerald           # emerald | amber | indigo | ruby | slate
ENGRAMVAULT_EMBEDDING_BACKEND=auto          # auto | fastembed | api | gemini | ollama | native
ENGRAMVAULT_SYNTHESIS_CONTEXT_TOKENS=8192   # 1024..32768 (grounded synthesis budget)
ENGRAMVAULT_WEB_PASSWORD=                   # Optional Web UI admin password (bypasses bootstrap file)
ENGRAMVAULT_API_TOKEN=                      # Optional legacy global Bearer token
ENGRAMVAULT_TRUSTED_WRITE_TOKEN=            # Optional delegated write token (X-EngramVault-Trusted-Write-Token)
ENGRAMVAULT_MASTER_KEY=                     # Optional Fernet key for secrets at rest
ENGRAMVAULT_MAX_UPLOAD_MB=100               # Streaming upload size ceiling
ENGRAMVAULT_LLM_PROVIDER=                   # Optional: ollama | openrouter | gemini | anthropic | openai | deepseek | grok
ENGRAMVAULT_JEV_ENABLED=false               # Optional System 1 Jev router (true | false)
ENGRAMVAULT_JEV_MODEL=typesafe/jev-1.13     # Jev model ID
ENGRAMVAULT_JEV_TIMEOUT=12.0                # Timeout (s) before local heuristic fallback
ENGRAMVAULT_PROXY_HEADERS=true              # Trust X-Forwarded-Proto/For from reverse proxies
ENGRAMVAULT_FORWARDED_ALLOW_IPS=127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
ENGRAMVAULT_AUTH_RATE_LIMIT_MAX=10          # Max failed auth attempts per IP before lockout
ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC=300  # Auth rate-limit sliding window (seconds)
ENGRAMVAULT_AUTH_LOCKOUT_SEC=300            # Temporary lockout duration after threshold (seconds)
```

---

## 🧪 Development, Frontend Build & Testing

```bash
# Run Python test suite & static type check
pytest
mypy engramvault/

# Rebuild pinned offline frontend assets & validate JS/CSP/SW/i18n
cd frontend && npm ci && npm run build && node ../scripts/check_frontend.mjs

# Run reproducible bilingual retrieval benchmark
python scripts/eval_retrieval.py
```

---

## 📄 License & Support

Released under the **MIT License**. See [LICENSE](LICENSE) for details.

*EngramVault is free and open source. If you find it useful, feel free to [buy me a coffee on Ko-fi ☕](https://ko-fi.com/gaskb).*
