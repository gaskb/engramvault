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
    if all("verification_status" in {column[1] for column in conn.execute(f"PRAGMA table_info({table})")} for table in ("statements", "decisions")):
        return  # A restored database may already have the migration schema.
    for table in ("statements", "decisions"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (verification_status IN ('PENDING','DISPUTED','REJECTED','USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT'))")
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


MIGRATIONS: List[Migration] = [
    Migration(
        version=1,
        name="initial_schema_backfill_and_indexes",
        apply=_m001_initial_schema_backfill_and_indexes,
    ),
    Migration(2, "knowledge_verification", _m002_knowledge_verification),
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
            logger.error("SQLite migration v%d (%s) failed and was rolled back", migration.version, migration.name)
            raise
        finally:
            conn.isolation_level = prev_isolation

    return current_version
