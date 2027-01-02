"""Lightweight, zero-dependency SQLite schema migration runner via PRAGMA user_version (Issue #23)."""

from dataclasses import dataclass
import logging
import sqlite3
from typing import Callable, List, Optional, Sequence

logger = logging.getLogger("engramvault.db.migrations")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


def _m001_initial_schema_backfill_and_indexes(conn: sqlite3.Connection) -> None:
    """
    Baseline migration (v1):
    - Ensures settings table exists for legacy DBs
    - Backfills statements_fts and decisions_fts when empty on populated DBs
    - Ensures partial embedding index and (provider, external_ref) index exist
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )

    s_cnt = conn.execute("SELECT COUNT(*) FROM statements").fetchone()[0]
    sf_cnt = conn.execute("SELECT COUNT(*) FROM statements_fts").fetchone()[0]
    if s_cnt > 0 and sf_cnt == 0:
        conn.execute(
            "INSERT INTO statements_fts(id, subject, predicate, object, notes) "
            "SELECT id, subject, predicate, object, COALESCE(notes, '') FROM statements"
        )

    d_cnt = conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    df_cnt = conn.execute("SELECT COUNT(*) FROM decisions_fts").fetchone()[0]
    if d_cnt > 0 and df_cnt == 0:
        conn.execute(
            "INSERT INTO decisions_fts(id, topic, decision_text) "
            "SELECT id, topic, decision_text FROM decisions"
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chunks_embedding_not_null ON chunks(id) WHERE embedding IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_conv_provider_extref ON conversations(provider, external_ref)"
    )


def _m002_knowledge_verification(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS verification_events (
        id INTEGER PRIMARY KEY, record_kind TEXT NOT NULL, record_id TEXT NOT NULL, action TEXT NOT NULL,
        reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL, previous_status TEXT NOT NULL, resulting_status TEXT NOT NULL
    )""")
    if all(
        "verification_status" in {column[1] for column in conn.execute(f"PRAGMA table_info({table})")}
        for table in ("statements", "decisions")
    ):
        return  # A restored database may already have the migration schema.
    for table in ("statements", "decisions"):
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (verification_status IN ('PENDING','DISPUTED','REJECTED','USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT'))"
        )
        conn.execute(f"ALTER TABLE {table} ADD COLUMN verified_at TEXT")
        conn.execute(f"ALTER TABLE {table} ADD COLUMN verified_by TEXT")
        conn.execute(f"CREATE INDEX idx_{table}_verification ON {table}(verification_status)")
    conn.execute("ALTER TABLE decisions ADD COLUMN author TEXT NOT NULL DEFAULT 'legacy'")
    # Only explicit manual user records are identifiable with certainty in the old schema.
    conn.execute("""UPDATE statements SET verification_status='USER_CONFIRMED',
        verified_at=COALESCE(valid_from, strftime('%Y-%m-%dT%H:%M:%SZ','now')), verified_by='legacy_user'
        WHERE statement_type='FACT' AND author='user' AND source_message_id IS NULL
        AND source_conversation_id IS NULL AND (notes IS NULL OR notes NOT LIKE 'Estratto da %')
        AND COALESCE(conflict_json, '') = ''""")
    conn.execute("""UPDATE statements SET verification_status='DISPUTED'
        WHERE COALESCE(conflict_json, '') <> ''""")
    _backfill_identifiable_source_evidence(conn)


def _backfill_identifiable_source_evidence(conn: sqlite3.Connection) -> None:
    """Revalidate legacy explicit user messages with the local deterministic parser only."""
    from engramvault.knowledge.extractor import KnowledgeExtractor, _strip_code_and_quotes
    from engramvault.knowledge.predicates import normalize_predicate, normalized_value, predicate_policy
    import json

    candidates_by_message = {}

    def candidates(message_id, conversation_id, text):
        if message_id not in candidates_by_message:
            items: list[dict] = []
            KnowledgeExtractor._collect_user_facts_and_decisions(
                _strip_code_and_quotes(text), "", message_id, conversation_id, items
            )
            candidates_by_message[message_id] = items
        return candidates_by_message[message_id]

    records = conn.execute("""SELECT s.id,s.subject,s.predicate,s.object,s.source_message_id,s.source_conversation_id,m.content
        FROM statements s JOIN messages m ON m.id=s.source_message_id AND m.conversation_id=s.source_conversation_id
        WHERE s.statement_type='FACT' AND s.author='user' AND s.verification_status='PENDING' AND m.role='user'
        AND s.notes IN ('Dichiarato dall''utente','Oggetto venduto/dismesso')""").fetchall()
    for rid, subject, predicate, value, mid, cid, text in records:
        if any(
            c["kind"] == "FACT"
            and c["subject"].casefold().strip() == subject.casefold().strip()
            and normalize_predicate(c["predicate"]) == normalize_predicate(predicate)
            and normalized_value(c["object"], predicate) == normalized_value(value, predicate)
            for c in candidates(mid, cid, text)
        ):
            conn.execute(
                "UPDATE statements SET verification_status='SOURCE_VERIFIED', verified_at=COALESCE(valid_from,strftime('%Y-%m-%dT%H:%M:%SZ','now')), verified_by='legacy_explicit_user_message' WHERE id=?",
                (rid,),
            )
    # Legacy decisions had no author column; only an exact re-extraction of the user's chosen text qualifies.
    decisions = conn.execute("""SELECT d.id,d.topic,d.decision_text,d.source_message_id,d.source_conversation_id,m.content,d.status
        FROM decisions d JOIN messages m ON m.id=d.source_message_id AND m.conversation_id=d.source_conversation_id
        WHERE d.status IN ('ADOPTED','ABANDONED') AND m.role='user' AND d.verification_status='PENDING'""").fetchall()
    for rid, topic, text, mid, cid, message, status in decisions:
        if text.strip().casefold() not in message.casefold():
            continue
        if any(
            c["kind"] == "DECISION"
            and c.get("status", "ADOPTED") == status
            and c["topic"].strip().casefold() == topic.strip().casefold()
            and c["decision_text"].strip().casefold() == text.strip().casefold()
            for c in candidates(mid, cid, message)
        ):
            conn.execute(
                "UPDATE decisions SET author='user',verification_status='SOURCE_VERIFIED', verified_at=COALESCE(decided_at,strftime('%Y-%m-%dT%H:%M:%SZ','now')), verified_by='legacy_explicit_user_message' WHERE id=?",
                (rid,),
            )
    # Conflicting current legacy singleton/boolean groups are ambiguous, even if both values have evidence.
    groups: dict[tuple[str, str], dict[str, list[str]]] = {}
    for (
        rid,
        subject,
        predicate,
        value,
    ) in conn.execute("""SELECT id,subject,predicate,object FROM statements
            WHERE statement_type='FACT' AND is_current=1 AND verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED')"""):
        canonical = normalize_predicate(predicate)
        if predicate_policy(canonical) in ("singleton", "boolean"):
            group = groups.setdefault((subject.strip().casefold(), canonical), {})
            group.setdefault(normalized_value(value, canonical), []).append(rid)
    for values in groups.values():
        if len(values) > 1:
            conflict = json.dumps(
                {
                    "has_conflict": True,
                    "conflict_type": "LEGACY_CONTRADICTION",
                    "explanation": "Conflicting current values in the legacy vault require review",
                }
            )
            conn.executemany(
                "UPDATE statements SET verification_status='DISPUTED', verified_at=NULL, verified_by=NULL, conflict_json=? WHERE id=?",
                [(conflict, rid) for ids in values.values() for rid in ids],
            )


def _m003_embedding_spaces(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS embedding_spaces (id TEXT PRIMARY KEY, descriptor TEXT NOT NULL)")
    if "embedding_space_id" not in {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}:
        conn.execute("ALTER TABLE chunks ADD COLUMN embedding_space_id TEXT REFERENCES embedding_spaces(id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_embedding_space ON chunks(embedding_space_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_embedding_missing ON chunks(id) WHERE embedding IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_embedding_unknown ON chunks(id) WHERE embedding_space_id IS NULL AND embedding IS NOT NULL")
    # FTS must be updated only for textual changes; identity invalidation is a nested UPDATE.
    conn.execute("DROP TRIGGER IF EXISTS chunks_au")
    conn.execute("""CREATE TRIGGER chunks_au AFTER UPDATE ON chunks
        WHEN old.chunk_text IS NOT new.chunk_text OR old.rowid IS NOT new.rowid BEGIN
        INSERT INTO chunks_fts(chunks_fts,rowid,chunk_text) VALUES('delete',old.rowid,old.chunk_text);
        INSERT INTO chunks_fts(rowid,chunk_text) VALUES(new.rowid,new.chunk_text); END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS chunks_clear_unlabelled_embedding AFTER UPDATE OF embedding,chunk_text ON chunks
        WHEN NEW.embedding_space_id IS NOT NULL AND NEW.embedding_space_id IS OLD.embedding_space_id
        AND (NEW.embedding IS NOT OLD.embedding OR NEW.chunk_text IS NOT OLD.chunk_text)
        BEGIN UPDATE chunks SET embedding_space_id=NULL WHERE id=NEW.id; END""")
    conn.execute("""CREATE TABLE IF NOT EXISTS embedding_reindex (
        id INTEGER PRIMARY KEY CHECK(id=1), target_space_id TEXT REFERENCES embedding_spaces(id),
        active_space_id TEXT REFERENCES embedding_spaces(id),
        generation TEXT NOT NULL, attempt TEXT NOT NULL, state TEXT NOT NULL,
        lease_until REAL NOT NULL DEFAULT 0, updated_at TEXT, error TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS embedding_reindex_failures (
        chunk_id TEXT PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
        generation TEXT NOT NULL, attempt TEXT NOT NULL, error TEXT NOT NULL
    )""")


def _m004_agent_credentials(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS agent_credentials (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, token_digest TEXT NOT NULL UNIQUE,
        scopes TEXT NOT NULL, created_at TEXT NOT NULL, revoked_at TEXT
    )""")
    conn.execute("INSERT OR IGNORE INTO settings(key,value,updated_at) VALUES ('security_access_policy','legacy',CURRENT_TIMESTAMP)")


def _m005_unify_relations_into_statements(conn: sqlite3.Connection) -> None:
    """Issue #36: add object_entity_id to statements and migrate legacy relations as PENDING FACTs."""
    stmt_cols = {row[1] for row in conn.execute("PRAGMA table_info(statements)")}
    if "object_entity_id" not in stmt_cols:
        conn.execute(
            "ALTER TABLE statements ADD COLUMN object_entity_id TEXT REFERENCES entities(id) ON DELETE SET NULL"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stmt_obj_entity ON statements(object_entity_id)")

    has_relations = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='relations'"
    ).fetchone()
    if not has_relations:
        return

    rows = conn.execute(
        """
        SELECT r.id, r.from_entity_id, r.to_entity_id, r.relation_type, r.source_message_id,
               e1.name AS from_name, e2.name AS to_name,
               m.conversation_id AS source_conversation_id, m.ts AS msg_ts
        FROM relations r
        JOIN entities e1 ON r.from_entity_id = e1.id
        JOIN entities e2 ON r.to_entity_id = e2.id
        LEFT JOIN messages m ON r.source_message_id = m.id
        """
    ).fetchall()

    for r in rows:
        rel_id, from_id, to_id, rel_type, src_msg_id, from_name, to_name, src_conv_id, msg_ts = r
        exists = conn.execute(
            """
            SELECT 1 FROM statements
            WHERE entity_id = ? AND object_entity_id = ? AND LOWER(predicate) = LOWER(?)
              AND is_current = 1 AND verification_status <> 'REJECTED'
            LIMIT 1
            """,
            (from_id, to_id, rel_type),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            """
            INSERT OR IGNORE INTO statements (
                id, entity_id, object_entity_id, statement_type, subject, predicate, object,
                author, confidence, source_message_id, source_conversation_id,
                valid_from, valid_until, is_current, supersedes_id, notes, conflict_json,
                verification_status, verified_at, verified_by
            ) VALUES (
                ?, ?, ?, 'FACT', ?, ?, ?,
                'assistant', 1.0, ?, ?,
                COALESCE(?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')), NULL, 1, NULL,
                'Migrated from legacy relations table', NULL,
                'PENDING', NULL, NULL
            )
            """,
            (rel_id, from_id, to_id, from_name, rel_type, to_name, src_msg_id, src_conv_id, msg_ts),
        )
    conn.execute("DELETE FROM relations")


def _m006_knowledge_layer_embeddings(conn: sqlite3.Connection) -> None:
    """Issue #64: persist FastEmbed vectors and embedding_space_id on statements and decisions."""
    for table in ("statements", "decisions"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "embedding" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN embedding BLOB")
        if "embedding_space_id" not in cols:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN embedding_space_id TEXT REFERENCES embedding_spaces(id)"
            )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_embedding_space ON {table}(embedding_space_id)"
        )


def _m007_memory_blocks(conn: sqlite3.Connection) -> None:
    """Issue #37: Core Memory Blocks with explicit character budgets."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_blocks (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            max_chars INTEGER NOT NULL DEFAULT 2000 CHECK(max_chars >= 100 AND max_chars <= 50000),
            category TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_blocks_active ON memory_blocks(is_active, label)")


def _m008_fts5_update_trigger_guards(conn: sqlite3.Connection) -> None:
    """Issue #74: guard statements_au and decisions_au so embedding-only updates do not rewrite FTS5."""
    conn.execute("DROP TRIGGER IF EXISTS statements_au")
    conn.execute(
        """
        CREATE TRIGGER statements_au AFTER UPDATE ON statements
        WHEN old.subject IS NOT new.subject
          OR old.predicate IS NOT new.predicate
          OR old.object IS NOT new.object
          OR old.notes IS NOT new.notes
        BEGIN
            DELETE FROM statements_fts WHERE id = old.id;
            INSERT INTO statements_fts(id, subject, predicate, object, notes)
            VALUES (new.id, new.subject, new.predicate, new.object, COALESCE(new.notes, ''));
        END
        """
    )
    conn.execute("DROP TRIGGER IF EXISTS decisions_au")
    conn.execute(
        """
        CREATE TRIGGER decisions_au AFTER UPDATE ON decisions
        WHEN old.topic IS NOT new.topic
          OR old.decision_text IS NOT new.decision_text
        BEGIN
            DELETE FROM decisions_fts WHERE id = old.id;
            INSERT INTO decisions_fts(id, topic, decision_text)
            VALUES (new.id, new.topic, new.decision_text);
        END
        """
    )


def _m009_immutable_source_excerpts(conn: sqlite3.Connection) -> None:
    """Issue #54: store bounded immutable source_excerpt on statements and decisions."""
    for table in ("statements", "decisions"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "source_excerpt" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN source_excerpt TEXT")


def _m010_drop_legacy_relations_table(conn: sqlite3.Connection) -> None:
    """Issue #79 (v3.0.0): drop the unused legacy relations table after v5 unification."""
    conn.execute("DROP TABLE IF EXISTS relations")


MIGRATIONS: List[Migration] = [
    Migration(
        version=1,
        name="initial_schema_backfill_and_indexes",
        apply=_m001_initial_schema_backfill_and_indexes,
    ),
    Migration(2, "knowledge_verification", _m002_knowledge_verification),
    Migration(3, "embedding_spaces_and_reindex", _m003_embedding_spaces),
    Migration(4, "scoped_agent_credentials", _m004_agent_credentials),
    Migration(5, "unify_relations_into_statements", _m005_unify_relations_into_statements),
    Migration(6, "knowledge_layer_embeddings", _m006_knowledge_layer_embeddings),
    Migration(7, "core_memory_blocks", _m007_memory_blocks),
    Migration(8, "fts5_update_trigger_guards", _m008_fts5_update_trigger_guards),
    Migration(9, "immutable_source_excerpts", _m009_immutable_source_excerpts),
    Migration(10, "drop_legacy_relations_table", _m010_drop_legacy_relations_table),
]

LATEST_SCHEMA_VERSION: int = MIGRATIONS[-1].version if MIGRATIONS else 0


def get_user_version(conn: sqlite3.Connection) -> int:
    """Returns SQLite PRAGMA user_version."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def run_migrations(
    conn: sqlite3.Connection,
    migrations: Optional[Sequence[Migration]] = None,
) -> int:
    """
    Applies all pending migrations with version > PRAGMA user_version in ascending order.
    Each migration runs inside an atomic transaction; on failure, the transaction is rolled
    back and the exception is propagated without advancing user_version.
    """
    plan = sorted(migrations if migrations is not None else MIGRATIONS, key=lambda m: m.version)
    current_version = get_user_version(conn)

    for migration in plan:
        if migration.version <= current_version:
            continue

        logger.info("Applying SQLite migration v%d (%s)...", migration.version, migration.name)
        prev_isolation = conn.isolation_level
        try:
            # Ensure any implicit transaction is closed before starting an explicit one
            if conn.in_transaction:
                conn.commit()
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            current_version = get_user_version(conn)
            if migration.version <= current_version:
                conn.execute("COMMIT")
                continue
            migration.apply(conn)
            conn.execute(f"PRAGMA user_version = {int(migration.version)}")
            conn.execute("COMMIT")
            current_version = migration.version
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            logger.error(
                "SQLite migration v%d (%s) failed and was rolled back", migration.version, migration.name
            )
            raise
        finally:
            conn.isolation_level = prev_isolation

    return current_version
