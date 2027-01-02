# EngramVault — Architettura di Sistema (`v3.0`)

[🇬🇧 English](ARCHITECTURE.md) · **Italiano** · [README](README.it.md) · [SECURITY](SECURITY.it.md)

---

## 1. Architettura Local-First a Due Livelli

EngramVault memorizza tutta la cronologia AI e la conoscenza distillata in un singolo database **SQLite (`vault.db`)** in modalità **WAL** (`PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`):

1. **Livello 1 — Archivio Conversazioni Immutabile**:
   - `conversations`, `messages`, `chunks` e `chunks_fts` (FTS5).
   - Le conversazioni sono deduplicate via `content_hash` (SHA-256) e aggiornate in-place per `(provider, external_ref)`.
   - Quando arrivano nuovi messaggi senza alterare il prefisso esistente, `ConversationRepository.update_with_chunks()` esegue un append incrementale preservando messaggi, chunk ed embedding esistenti.
   - Se un messaggio sorgente viene modificato o troncato, i fatti/decisioni verificati collegati passano a `DISPUTED` (`SOURCE_CHANGED`) con audit in `verification_events`, mantenendo leggibile il `source_excerpt` immutabile (fino a 500 caratteri).
2. **Livello 2 — Knowledge Layer Epistemico & Grafo Unificato**:
   - `memory_blocks`: **Core Memory Blocks** sempre attivi con budget caratteri esplicito (`100..50000`), iniettati in testa a `/context` e `/ask`.
   - `entities`: Entità normalizzate (`normalized_name`, `category`).
   - `statements` (+ `statements_fts`): Archiviazione unificata di `FACT`, `CLAIM` e **archi del Knowledge Graph** (`object_entity_id`), con storicizzazione SCD Type 2 (`valid_from`, `valid_until`, `is_current`, `supersedes_id`), ciclo di verifica (`PENDING`, `DISPUTED`, `REJECTED`, `USER_CONFIRMED`, `SOURCE_VERIFIED`, `AUTHORIZED_AGENT`), `source_excerpt` ed embedding 384-dim persistenti (`embedding`, `embedding_space_id`).
   - `decisions` (+ `decisions_fts`): Decisioni architetturali e personali (`EVALUATING`, `ADOPTED`, `ABANDONED`, `SUPERSEDED`) con verifica, `source_excerpt` ed embedding 384-dim.
   - `verification_events`: Log di audit immutabile per tutte le transizioni di curation (`confirm`, `reject`, `edit`, `archive`, `forget`, `source_changed`).

---

## 2. Migrazioni Schema (`PRAGMA user_version`)

Le migrazioni in `engramvault/db/migrations.py` sono atomiche (`BEGIN IMMEDIATE`):

| Versione | Migrazione | Sintesi |
|---|---|---|
| `v1` | `initial_schema_backfill_and_indexes` | Tabella `settings`, backfill FTS5, indici `external_ref` ed embedding. |
| `v2` | `knowledge_verification` | Colonne di verifica + tabella di audit `verification_events`. |
| `v3` | `embedding_spaces_and_reindex` | `embedding_spaces`, `embedding_reindex`, trigger FTS5 `chunks_au` con guardia. |
| `v4` | `scoped_agent_credentials` | Tabella `agent_credentials` e policy di accesso. |
| `v5` | `unify_relations_into_statements` | `statements.object_entity_id` e migrazione delle vecchie righe `relations`. |
| `v6` | `knowledge_layer_embeddings` | `embedding` e `embedding_space_id` su `statements` e `decisions`. |
| `v7` | `core_memory_blocks` | Tabella `memory_blocks`. |
| `v8` | `fts5_update_trigger_guards` | Guardie `WHEN` sui trigger FTS5 `statements_au` e `decisions_au`. |
| `v9` | `immutable_source_excerpts` | Colonna `source_excerpt` limitata su `statements` e `decisions`. |
| `v10` | `drop_legacy_relations_table` | Rimozione della tabella legacy vuota `relations` (`v3.0.0`). |

---

## 3. Retrieval, Embedding & Sintesi Citata

- **Motore Embedding Condiviso (`engramvault/search/embeddings.py`)**: Un'unica istanza thread-safe di `EmbeddingEngine` per processo serve ingestione, ricerca ibrida, deduplica e reindex senza duplicare modelli ONNX in RAM. Modalità `auto`: **FastEmbed** locale (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, 384d) con fallback `native` e tracciamento esplicito di `embedding_space_id`.
- **Ricerca Ibrida (`engramvault/search/hybrid.py`, `db/repositories/search.py`)**: Combina SQLite FTS5 BM25 e similarità coseno tramite Reciprocal Rank Fusion (RRF) sia sui `chunks` sia sul Knowledge Layer (`statements`, `decisions`).
- **Query Planner (`engramvault/knowledge/query_planner.py`, `synthesis_context.py`)**:
  - `extractive`: Ricerca ibrida diretta sui chunk.
  - `structured`: Fatti verificati, decisioni e timeline SCD Type 2 filtrati per query (esclusi i `REJECTED`).
  - `synthetic`: Assembla evidenze limitate dal budget token (Core Memory Blocks attivi, fatti verificati, relazioni del grafo, decisioni e chunk ordinati) e sintetizza risposte citate in locale o tramite il provider LLM configurato (`ollama`, `openrouter`, `gemini`, `anthropic`, `openai`, `deepseek`, `grok`), con supporto opzionale a Jev System 1.

---

## 4. Interfaccia Agenti: REST `v1` & MCP `2.0`

- **MCP `2.0` (`engramvault/mcp/`)**: Espone 11 tool canonici `engramvault_*` su Streamable HTTP (`POST /mcp`) e `stdio` (`python -m engramvault.mcp_server`):
  - Lettura (`memory:read`): `engramvault_get_context`, `engramvault_get_blocks`, `engramvault_search`, `engramvault_ask`, `engramvault_get_conversation`, `engramvault_get_entity_graph`.
  - Scrittura (`memory:write`): `engramvault_remember_fact`, `engramvault_remember_decision`, `engramvault_remember_relation`.
  - Curation (`memory:curate`): `engramvault_forget_fact`, `engramvault_update_block`.
- **Backup & Restore (`Database.backup_to` / `Database.restore_from`)**: Snapshot SQLite atomici online via `VACUUM INTO` e comando `engramvault restore` con `PRAGMA integrity_check`, snapshot di sicurezza pre-ripristino e verifica della master key.
