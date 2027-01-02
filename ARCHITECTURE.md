# EngramVault — System Architecture (`v3.1`)

**English** · [🇮🇹 Italiano](ARCHITECTURE.it.md) · [README](README.md) · [SECURITY](SECURITY.md)

---

## 1. Two-Layer Local-First Architecture

EngramVault stores all AI conversation history and curated knowledge in a single **SQLite (`vault.db`)** database running in **WAL mode** (`PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`):

1. **Layer 1 — Immutable Conversation Archive**:
   - `conversations`, `messages`, `chunks`, and `chunks_fts` (FTS5).
   - Conversations are deduplicated by `content_hash` (SHA-256) and upserted incrementally by `(provider, external_ref)`.
   - When new messages are appended without modifying the existing prefix, `ConversationRepository.update_with_chunks()` preserves existing prefix messages, chunks, and embeddings intact.
   - If a source message is modified or truncated, derived verified facts/decisions are transitioned to `DISPUTED` (`SOURCE_CHANGED`) with an audit trail in `verification_events`, while their immutable `source_excerpt` (up to 500 chars) remains readable.
2. **Layer 2 — Epistemic Knowledge Layer & Unified Graph**:
   - `memory_blocks`: Always-on **Core Memory Blocks** with explicit character budgets (`100..50000` chars), injected at the top of `/context` and `/ask`.
   - `entities`: Normalized entities (`normalized_name`, `category`).
   - `statements` (+ `statements_fts`): Unified storage for `FACT`, `CLAIM`, and **Knowledge Graph edges** (`object_entity_id`), with SCD Type 2 temporality (`valid_from`, `valid_until`, `is_current`, `supersedes_id`), verification lifecycle (`PENDING`, `DISPUTED`, `REJECTED`, `USER_CONFIRMED`, `SOURCE_VERIFIED`, `AUTHORIZED_AGENT`), `source_excerpt`, and persisted 384-dim embeddings (`embedding`, `embedding_space_id`).
   - `decisions` (+ `decisions_fts`): Architectural and personal decisions (`EVALUATING`, `ADOPTED`, `ABANDONED`, `SUPERSEDED`) with verification status, `source_excerpt`, and persisted 384-dim embeddings.
   - `verification_events`: Immutable audit log for review actions (`confirm`, `reject`, `edit`, `archive`, `forget`, `source_changed`).

```mermaid
erDiagram
    conversations ||--o{ messages : contains
    conversations ||--o{ chunks : splits_into
    messages ||--o{ chunks : sources
    entities ||--o{ statements : subject_of
    entities ||--o{ statements : object_of
    statements ||--o{ verification_events : audited_by
    decisions ||--o{ verification_events : audited_by
    embedding_spaces ||--o{ chunks : labels
    embedding_spaces ||--o{ statements : labels
    embedding_spaces ||--o{ decisions : labels
    memory_blocks {
        text id PK
        text label UK
        text title
        text content
        int max_chars
        text category
        int is_active
    }
    agent_credentials {
        text id PK
        text name
        text token_digest UK
        text scopes
        text created_at
        text revoked_at
    }
```

---

## 2. Schema Migrations (`PRAGMA user_version`)

Migrations in `engramvault/db/migrations.py` run atomically inside `BEGIN IMMEDIATE` transactions:

| Version | Migration | Summary |
|---|---|---|
| `v1` | `initial_schema_backfill_and_indexes` | Settings table, FTS5 backfill, `external_ref` & embedding indexes. |
| `v2` | `knowledge_verification` | Verification columns + `verification_events` audit table. |
| `v3` | `embedding_spaces_and_reindex` | `embedding_spaces`, `embedding_reindex`, guarded `chunks_au` FTS5 trigger. |
| `v4` | `scoped_agent_credentials` | `agent_credentials` table & access policy setting. |
| `v5` | `unify_relations_into_statements` | `statements.object_entity_id` + migration of legacy `relations` rows. |
| `v6` | `knowledge_layer_embeddings` | `embedding` & `embedding_space_id` on `statements` and `decisions`. |
| `v7` | `core_memory_blocks` | `memory_blocks` table. |
| `v8` | `fts5_update_trigger_guards` | `WHEN` guards on `statements_au` and `decisions_au` FTS5 triggers. |
| `v9` | `immutable_source_excerpts` | Bounded `source_excerpt` on `statements` and `decisions`. |
| `v10` | `drop_legacy_relations_table` | Drops emptied legacy `relations` table (`v3.0.0`). |

---

## 3. Retrieval, Embeddings & Grounded Synthesis

- **Shared Embedding Engine (`engramvault/search/embeddings.py`)**: A single thread-safe process-wide `EmbeddingEngine` serves ingestion, hybrid search, knowledge dedup, and reindexing, avoiding duplicate ONNX models in RAM. Default `auto` mode uses local **FastEmbed** (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, 384-dim) with deterministic `native` fallback and explicit `embedding_space_id` tracking.
- **Hybrid Search & Vector Caches (`engramvault/search/hybrid.py`, `knowledge/embeddings.py`, `db/repositories/search.py`)**: Combines SQLite FTS5 BM25 and cosine vector similarity via Reciprocal Rank Fusion (RRF) across both `chunks` and the Knowledge Layer (`statements`, `decisions`).
  - `HybridSearcher` validates chunk embeddings with vectorized NumPy operations and incrementally appends newly inserted chunks (`vector_full_epoch` vs `vector_epoch`) without reloading the full matrix on append-only conversation syncs.
  - `KnowledgeVectorCache` caches statement and decision vector matrices across both `KnowledgeSearchRepository` and enrichment deduplication (`knowledge/dedup.py`), invalidating automatically on Knowledge Layer mutations or cross-process SQLite `PRAGMA data_version` changes.
- **Query-Scoped Core Memory Blocks (`db/repositories/context.py`)**: When `engramvault_get_context` or `/api/v1/agent/context` is called with a `query` and no explicit `categories`/`blocks`, global blocks (`category IS NULL`) are always included while category-tagged blocks are filtered to categories matching the query or matched facts (override with `include_all_blocks=true`). A zero-LLM draft helper (`GET /api/memory-blocks/{label}/draft-updates`, CLI `engramvault draft-block <label>`) proposes updates from verified facts/decisions created or confirmed since `block.updated_at`.
- **Query Planning (`engramvault/knowledge/query_planner.py`, `synthesis_context.py`)**:
  - `extractive`: Direct hybrid chunk search.
  - `structured`: Query-filtered verified facts, decisions, and SCD Type 2 timeline (excluding `REJECTED`).
  - `synthetic`: Assembles bounded evidence (active Core Memory Blocks, verified facts, graph relations, decisions, and ranked chunks within `ENGRAMVAULT_SYNTHESIS_CONTEXT_TOKENS * 4` bytes) and synthesizes cited answers locally or via the configured LLM provider (`ollama`, `openrouter`, `gemini`, `anthropic`, `openai`, `deepseek`, `grok`), optionally assisted by Jev System 1 routing/reranking.

---

## 4. Agent Interface: REST `v1` & MCP `2.0`

- **MCP `2.0` (`engramvault/mcp/`)**: Exposes 11 canonical `engramvault_*` tools over Streamable HTTP (`POST /mcp`) and `stdio` (`python -m engramvault.mcp_server`):
  - Read (`memory:read`): `engramvault_get_context`, `engramvault_get_blocks`, `engramvault_search`, `engramvault_ask`, `engramvault_get_conversation`, `engramvault_get_entity_graph`.
  - Write (`memory:write`): `engramvault_remember_fact`, `engramvault_remember_decision`, `engramvault_remember_relation`.
  - Curate (`memory:curate`): `engramvault_forget_fact`, `engramvault_update_block`.
- **Backup & Restore (`Database.backup_to` / `Database.restore_from`)**: Online atomic SQLite backups via `VACUUM INTO` (with Docker helper `deploy/docker-backup.sh`), and verified `engramvault restore` with live-server flock/SQLite write-lock detection (`--force` override), `PRAGMA integrity_check`, automatic pre-restore safety snapshots, and master-key decryption verification.

---

## 5. Architectural Decisions on Optional Subsystems (`v3.1`, Issue `#85`)

Two optional subsystems were explicitly audited after `v3.0.0` to keep long-term maintenance bounded without introducing breaking removals in a minor release:

1. **TypeSafe Jev System 1 (`engramvault/llm/jev*.py`, `/api/jev/*`) — Keep as Optional / Maintenance-Only**:
   - **Status**: Disabled by default (`jev_enabled=false`). Kept intact across `3.x` for users running a local small model for query routing/reranking, with no new feature expansion planned.
   - **Exit criterion**: Candidate for extraction into an external plugin or removal in `v4.0` if adoption remains minimal.
2. **Legacy Regex Heuristic Extractor (`engramvault/knowledge/extractor.py`) — Keep as Offline Fallback & Migration Dependency**:
   - **Status**: Bypassed whenever an LLM provider is configured (`KnowledgeEnricher`), and invoked only for zero-LLM offline extraction plus deterministic re-validation inside historical migration `v2` (`_backfill_identifiable_source_evidence`).
   - **Exit criterion**: Frozen (bugfix-only, no new regex rules). Any replacement in `v4.0` must first decouple `migrations.py` v2 backfill from `KnowledgeExtractor`.
