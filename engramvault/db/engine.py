"""SQLite Database facade delegating domain persistence to focused repositories."""

from datetime import datetime, timezone
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from engramvault.adapters.base import NormalizedConversation
from engramvault.db.migrations import get_user_version, run_migrations
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.db.repositories import (
    ContextRepository,
    ConversationRepository,
    GraphRepository,
    KnowledgeRepository,
    KnowledgeSearchRepository,
    MemoryBlocksRepository,
)
from engramvault.db.repositories.verification import VerificationRepository
from engramvault.security.crypto import (
    SecretCipher,
    SecretDecryptionError,
    is_secret_setting_key,
)

if TYPE_CHECKING:
    from engramvault.knowledge.embeddings import KnowledgeVectorCache

logger = logging.getLogger("engramvault.db")

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def utc_now_iso() -> str:
    """Returns current UTC timestamp in ISO-8601 format (YYYY-MM-DDTHH:MM:SSZ)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    """Thread-safe SQLite facade for conversations, knowledge layer, graph, search, and settings."""

    def __init__(self, db_path: Path | str, master_key: Optional[str] = None):
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._thread_local = threading.local()
        self._open_conns_lock = threading.Lock()
        self._open_conns: set[sqlite3.Connection] = set()
        self._epoch_lock = threading.Lock()
        self._vector_epoch = 0
        self._vector_full_epoch = 0
        from engramvault.knowledge.embeddings import KnowledgeVectorCache

        self._knowledge_vector_cache = KnowledgeVectorCache(self.db_path)
        self._cipher = SecretCipher(db_path=self.db_path, master_key=master_key)
        self._init_db()

        self._conversations = ConversationRepository(self.get_connection)
        self._knowledge = KnowledgeRepository(self.get_connection)
        self._graph = GraphRepository(self.get_connection)
        self._search = KnowledgeSearchRepository(
            self.get_connection, vector_cache=self._knowledge_vector_cache
        )
        self._memory_blocks = MemoryBlocksRepository(self.get_connection)
        self._context = ContextRepository(self._knowledge, self._search, self._memory_blocks)
        self.verification = VerificationRepository(
            self.get_connection, on_mutate=self.bump_knowledge_vector_epoch
        )

    @property
    def vector_epoch(self) -> int:
        return self._vector_epoch

    @property
    def vector_full_epoch(self) -> int:
        return self._vector_full_epoch

    @property
    def knowledge_vector_cache(self) -> "KnowledgeVectorCache":
        return self._knowledge_vector_cache

    def bump_vector_epoch(self, append_only: bool = False) -> int:
        with self._epoch_lock:
            self._vector_epoch += 1
            if not append_only:
                self._vector_full_epoch += 1
            return self._vector_epoch

    def bump_knowledge_vector_epoch(self) -> int:
        return self._knowledge_vector_cache.invalidate()

    def get_connection(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._thread_local, "conn", None)
        if conn is not None:
            try:
                conn.execute("SELECT 1")
                return conn
            except sqlite3.Error:
                with self._open_conns_lock:
                    self._open_conns.discard(conn)
                self._thread_local.conn = None

        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        with self._open_conns_lock:
            self._open_conns.add(conn)
        self._thread_local.conn = conn
        return conn

    def close(self) -> int:
        """Closes all tracked SQLite connections opened by this Database instance (#84)."""
        with self._open_conns_lock:
            conns = list(self._open_conns)
            self._open_conns.clear()
        closed = 0
        for conn in conns:
            try:
                conn.close()
                closed += 1
            except sqlite3.Error:
                pass
        self._thread_local.conn = None
        return closed

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _init_db(self):
        with self.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            fresh = get_user_version(conn) == 0 and not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversations'"
            ).fetchone()
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO settings(key,value,updated_at) VALUES ('security_access_policy',?,CURRENT_TIMESTAMP)",
                         ("protected" if fresh else "legacy",))
        with self.get_connection() as conn:
            schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
            conn.executescript(schema_sql)
            run_migrations(conn)
        self.migrate_plaintext_secrets()

    def get_schema_version(self) -> int:
        with self.get_connection() as conn:
            return get_user_version(conn)

    def migrate_plaintext_secrets(self) -> int:
        """Transparently encrypts any legacy plaintext secret rows in `settings`."""
        migrated = 0
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.get_connection() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            updates = []
            for row in rows:
                k = row["key"]
                v = row["value"]
                if is_secret_setting_key(k) and v and not self._cipher.is_encrypted(v):
                    updates.append((self._cipher.encrypt(v), now_iso, k))
            if updates:
                conn.executemany(
                    "UPDATE settings SET value = ?, updated_at = ? WHERE key = ?",
                    updates,
                )
                conn.commit()
                migrated = len(updates)
                logger.info("Encrypted %d legacy plaintext secret setting(s) at rest", migrated)
        return migrated

    # --- Conversations ---

    def conversation_exists_by_hash(self, content_hash: str) -> bool:
        return self._conversations.exists_by_hash(content_hash)

    def get_conversation_by_external_ref(
        self, provider: str, external_ref: str
    ) -> Optional[Dict[str, Any]]:
        return self._conversations.get_by_external_ref(provider, external_ref)

    def insert_conversation_with_chunks(
        self,
        conv: NormalizedConversation,
        chunk_texts_with_vectors: Sequence[Tuple[int, str, Optional[bytes]]],
    ) -> str:
        conv_id = self._conversations.insert_with_chunks(conv, chunk_texts_with_vectors)
        self.bump_vector_epoch(append_only=True)
        return conv_id

    def update_conversation_with_chunks(
        self,
        conv_id: str,
        conv: NormalizedConversation,
        chunk_texts_with_vectors: Sequence[Tuple[int, str, Optional[bytes]]],
        append_only: bool = False,
    ) -> Dict[str, Any]:
        res = self._conversations.update_with_chunks(conv_id, conv, chunk_texts_with_vectors, append_only=append_only)
        incremental = bool(res.get("incremental"))
        self.bump_vector_epoch(append_only=incremental)
        if not incremental:
            self.bump_knowledge_vector_epoch()
        return res

    def deduplicate_conversations(self) -> Dict[str, int]:
        res = self._conversations.deduplicate_by_external_ref()
        if res.get("conversations_deleted", 0) > 0:
            self.bump_vector_epoch(append_only=False)
            self.bump_knowledge_vector_epoch()
        return res

    def get_conversation(self, conv_id: str) -> Optional[Dict[str, Any]]:
        return self._conversations.get(conv_id)

    def list_conversations(
        self,
        limit: int = 50,
        offset: int = 0,
        provider: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return self._conversations.list(limit=limit, offset=offset, provider=provider, query=query)

    def delete_conversation(self, conv_id: str) -> bool:
        deleted = self._conversations.delete(conv_id)
        if deleted:
            self.bump_vector_epoch(append_only=False)
            self.bump_knowledge_vector_epoch()
        return deleted

    def get_unenriched_conversations(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        return self._conversations.get_unenriched(limit=limit)

    def count_unenriched_conversations(self) -> int:
        return self._conversations.count_unenriched()

    def mark_conversation_enriched(self, conv_id: str, model_name: str, extracted_count: int):
        self._conversations.mark_enriched(conv_id, model_name, extracted_count)

    # --- Knowledge Layer ---

    def upsert_entity(self, name: str, category: str = "general") -> str:
        return self._knowledge.upsert_entity(name, category)

    def insert_statement(self, stmt: StatementRecord, deduplicate: bool = False) -> str:
        res = self._knowledge.insert_statement(stmt, deduplicate=deduplicate)
        self.bump_knowledge_vector_epoch()
        return res

    def invalidate_statement(self, stmt_id: str, valid_until: str, supersedes_id: Optional[str] = None):
        self._knowledge.invalidate_statement(stmt_id, valid_until, supersedes_id)
        self.bump_knowledge_vector_epoch()

    def insert_decision(self, dec: DecisionRecord, deduplicate: bool = False) -> str:
        res = self._knowledge.insert_decision(dec, deduplicate=deduplicate)
        self.bump_knowledge_vector_epoch()
        return res

    def get_entities(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        return self._knowledge.get_entities(category=category)

    def get_entity_categories(self) -> List[str]:
        return self._knowledge.get_entity_categories()

    def get_statements(
        self,
        entity_id: Optional[str] = None,
        statement_type: Optional[str] = None,
        is_current: Optional[int] = None,
        predicate: Optional[str] = None,
        category: Optional[str] = None,
        categories: Optional[Any] = None,
        limit: Optional[int] = None,
        offset: int = 0,
        trusted_only: bool = False,
        subject: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return self._knowledge.get_statements(
            entity_id=entity_id,
            statement_type=statement_type,
            is_current=is_current,
            predicate=predicate,
            category=category,
            categories=categories,
            limit=limit,
            offset=offset,
            trusted_only=trusted_only,
            subject=subject,
        )

    def get_entities_with_statements(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        return self._knowledge.get_entities_with_statements(category=category)

    def get_decisions(
        self,
        status: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        return self._knowledge.get_decisions(status=status, query=query, limit=limit, offset=offset)

    def get_timeline(
        self,
        subject: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        return self._knowledge.get_timeline(subject=subject, query=query, limit=limit, offset=offset)

    def update_statement(
        self,
        stmt_id: str,
        statement_type: Optional[str] = None,
        is_current: Optional[int] = None,
        notes: Optional[str] = None,
        conflict_json: Optional[str] = None,
    ) -> bool:
        ok = self._knowledge.update_statement(
            stmt_id=stmt_id,
            statement_type=statement_type,
            is_current=is_current,
            notes=notes,
            conflict_json=conflict_json,
        )
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def delete_statement(self, stmt_id: str) -> bool:
        ok = self._knowledge.delete_statement(stmt_id)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def update_decision(
        self,
        dec_id: str,
        status: Optional[str] = None,
        decision_text: Optional[str] = None,
    ) -> bool:
        ok = self._knowledge.update_decision(dec_id=dec_id, status=status, decision_text=decision_text)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def delete_decision(self, dec_id: str) -> bool:
        ok = self._knowledge.delete_decision(dec_id)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def update_entity(
        self,
        entity_id: str,
        name: Optional[str] = None,
        category: Optional[str] = None,
    ) -> bool:
        ok = self._knowledge.update_entity(entity_id=entity_id, name=name, category=category)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def delete_entity(self, entity_id: str) -> bool:
        ok = self._knowledge.delete_entity(entity_id)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def reset_knowledge_layer(self, wipe_all: bool = False) -> Dict[str, int]:
        res = self._knowledge.reset_knowledge_layer(wipe_all=wipe_all)
        self.bump_knowledge_vector_epoch()
        return res

    def get_conversation_knowledge(self, conv_id: str) -> Dict[str, Any]:
        return self._knowledge.get_conversation_knowledge(conv_id)

    def cleanup_heuristic_noise(self) -> Dict[str, int]:
        res = self._knowledge.cleanup_heuristic_noise()
        self.bump_knowledge_vector_epoch()
        return res

    def forget_statement(
        self,
        statement_id: Optional[str] = None,
        subject: Optional[str] = None,
        predicate: Optional[str] = None,
        object_value: Optional[str] = None,
        reason: Optional[str] = None,
        allow_trusted_invalidation: bool = True,
        reviewer: str = "user",
    ) -> Dict[str, Any]:
        res = self._knowledge.forget_statement(
            statement_id=statement_id,
            subject=subject,
            predicate=predicate,
            object_value=object_value,
            reason=reason,
            allow_trusted_invalidation=allow_trusted_invalidation,
            reviewer=reviewer,
        )
        if res.get("status") == "forgotten":
            self.bump_knowledge_vector_epoch()
        return res

    # --- Graph ---

    def insert_relation(
        self,
        rel: RelationRecord,
        verification_status: Optional[str] = None,
        author: str = "user",
        notes: Optional[str] = None,
    ) -> str:
        res = self._graph.insert_relation(
            rel,
            verification_status=verification_status,
            author=author,
            notes=notes,
        )
        self.bump_knowledge_vector_epoch()
        return res

    def delete_relation(self, rel_id: str) -> bool:
        ok = self._graph.delete_relation(rel_id)
        if ok:
            self.bump_knowledge_vector_epoch()
        return ok

    def get_relations(
        self,
        entity_id: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> List[Dict[str, Any]]:
        return self._graph.get_relations(
            entity_id=entity_id,
            relation_type=relation_type,
            limit=limit,
            offset=offset,
            include_historical=include_historical,
            trusted_only=trusted_only,
        )

    def find_related_entities(
        self,
        entity_ids: List[str],
        limit: int = 50,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> List[Dict[str, Any]]:
        return self._graph.find_related_entities(
            entity_ids=entity_ids,
            limit=limit,
            include_historical=include_historical,
            trusted_only=trusted_only,
        )

    def get_entity_graph(
        self,
        entity_name_or_id: str,
        depth: int = 1,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> Dict[str, Any]:
        return self._graph.get_entity_graph(
            entity_name_or_id=entity_name_or_id,
            depth=depth,
            include_historical=include_historical,
            trusted_only=trusted_only,
        )

    def merge_entities(self, source_id: str, target_id: str) -> Dict[str, Any]:
        res = self._graph.merge_entities(source_id=source_id, target_id=target_id)
        self.bump_knowledge_vector_epoch()
        return res

    def find_duplicate_entities(self, category: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        return self._graph.find_duplicate_entities(category=category, limit=limit)

    def get_curation_review_queue(
        self,
        item_type: Optional[str] = None,
        stale_days: int = 30,
        confidence_threshold: float = 0.7,
        limit: int = 50,
        offset: int = 0,
        q: Optional[str] = None,
        include_assistant_claims: bool = False,
        author: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.verification.queue(
            item_type,
            stale_days,
            confidence_threshold,
            limit,
            offset,
            q=q,
            include_assistant_claims=include_assistant_claims,
            author=author,
        )

    # --- Backup & Maintenance (Issue #16) ---

    def backup_to(
        self,
        target_path: Optional[Path | str] = None,
        backup_dir: Optional[Path | str] = None,
        keep: int = 7,
        strip_secrets: bool = False,
    ) -> Dict[str, Any]:
        """Creates an atomic, defragmented online SQLite backup using `VACUUM INTO` and rotates old snapshots."""
        t0 = time.perf_counter()
        b_dir = Path(backup_dir) if backup_dir else (self.db_path.parent / "backups")
        b_dir.mkdir(parents=True, exist_ok=True)

        if target_path:
            t_path = Path(target_path)
            if t_path.is_dir():
                ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                t_path = t_path / f"vault-backup-{ts_tag}.db"
            else:
                t_path.parent.mkdir(parents=True, exist_ok=True)
                b_dir = t_path.parent
        else:
            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            t_path = b_dir / f"vault-backup-{ts_tag}.db"

        t_path_resolved = t_path.resolve()
        if t_path_resolved == self.db_path.resolve():
            raise ValueError("Il percorso di backup non può coincidere con il database attivo")
        if t_path_resolved.exists():
            t_path_resolved.unlink()

        with self.get_connection() as conn:
            conn.execute("VACUUM INTO ?", (str(t_path_resolved),))

        stripped_secrets = 0
        if strip_secrets and t_path_resolved.exists():
            bconn = sqlite3.connect(str(t_path_resolved))
            try:
                rows = bconn.execute("SELECT key FROM settings").fetchall()
                secret_keys = [(r[0],) for r in rows if is_secret_setting_key(r[0])]
                if secret_keys:
                    bconn.executemany("DELETE FROM settings WHERE key = ?", secret_keys)
                    stripped_secrets = len(secret_keys)
                stripped_secrets += bconn.execute("DELETE FROM agent_credentials").rowcount
                bconn.commit()
                bconn.execute("VACUUM")
            finally:
                bconn.close()

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        size_bytes = t_path_resolved.stat().st_size if t_path_resolved.exists() else 0

        rotated = 0
        if keep and keep > 0:
            backups = sorted(
                b_dir.glob("vault-backup-*.db"),
                key=lambda p: (p.stat().st_mtime, p.name),
                reverse=True,
            )
            for old_b in backups[int(keep) :]:
                try:
                    old_b.unlink()
                    rotated += 1
                except Exception:
                    pass

        return {
            "status": "success",
            "path": str(t_path_resolved),
            "filename": t_path_resolved.name,
            "size_bytes": size_bytes,
            "duration_ms": elapsed_ms,
            "rotated_deleted": rotated,
            "created_at": utc_now_iso(),
        }

    @staticmethod
    def _is_target_db_active(dst: Path) -> Optional[str]:
        """Detects a live serve lockfile or an active SQLite write lock on `dst` (#83)."""
        lock_path = dst.with_name(dst.name + ".serve.lock")
        if lock_path.exists():
            try:
                import fcntl

                with open(lock_path, "r+", encoding="utf-8") as handle:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        return "an active EngramVault server holds the live database lock"
            except OSError:
                pass

        if dst.exists() and dst.stat().st_size > 0:
            probe = None
            try:
                probe = sqlite3.connect(str(dst), timeout=0.2, isolation_level=None)
                probe.execute("BEGIN EXCLUSIVE")
                probe.execute("ROLLBACK")
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                    return "another process holds an active SQLite lock on the target database"
            except sqlite3.DatabaseError:
                pass
            finally:
                if probe is not None:
                    try:
                        probe.close()
                    except sqlite3.Error:
                        pass
        return None

    @classmethod
    def restore_from(
        cls,
        backup_path: Path | str,
        target_db_path: Path | str,
        master_key: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Restores a SQLite backup onto `target_db_path` with:
        1. Active server/DB lock guard unless `force=True` (#83)
        2. `PRAGMA integrity_check` and EngramVault schema validation on the backup
        3. Automatic pre-restore safety snapshot of the existing target DB (if present)
        4. Atomic replacement (plus stale WAL/SHM cleanup)
        5. Explicit master-key verification/warning for encrypted settings (#77)
        """
        import os
        import shutil
        from engramvault.security.crypto import ENC_PREFIX, SecretCipher

        src = Path(backup_path).expanduser().resolve()
        dst = Path(target_db_path).expanduser().resolve()

        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"Backup file not found: {src}")
        if src == dst:
            raise ValueError("Backup source path cannot be identical to target database path")

        if not force:
            active_reason = cls._is_target_db_active(dst)
            if active_reason:
                raise RuntimeError(
                    f"Refusing to restore onto '{dst}': {active_reason}. "
                    "Stop the EngramVault server first (e.g. `docker compose stop`), or pass --force to override."
                )

        # 1. Verify SQLite integrity and minimal EngramVault tables before touching target
        try:
            bconn = sqlite3.connect(str(src))
            try:
                integrity_rows = [r[0] for r in bconn.execute("PRAGMA integrity_check").fetchall()]
                if integrity_rows != ["ok"]:
                    raise ValueError(f"Backup failed PRAGMA integrity_check: {integrity_rows}")
                tables = {
                    r[0]
                    for r in bconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                required_tables = {"conversations", "statements", "settings"}
                missing_tables = required_tables - tables
                if missing_tables:
                    raise ValueError(f"Backup is missing required EngramVault tables: {sorted(missing_tables)}")
                secret_rows = [
                    (r[0], r[1])
                    for r in bconn.execute("SELECT key, value FROM settings").fetchall()
                    if is_secret_setting_key(r[0]) and r[1]
                ]
            finally:
                bconn.close()
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Backup is not a valid SQLite database: {exc}") from exc

        # 2. Automatic pre-restore safety snapshot when target exists
        safety_snapshot: Optional[str] = None
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.stat().st_size > 0:
            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            backups_dir = dst.parent / "backups"
            backups_dir.mkdir(parents=True, exist_ok=True)
            snap_path = backups_dir / f"pre-restore-{ts_tag}.db"
            try:
                tconn = sqlite3.connect(str(dst))
                try:
                    tconn.execute("VACUUM INTO ?", (str(snap_path),))
                finally:
                    tconn.close()
            except sqlite3.Error:
                shutil.copy2(dst, snap_path)
            safety_snapshot = str(snap_path)

        # 3. Check master key presence BEFORE SecretCipher could auto-create a fresh key
        key_file = dst.parent / ".engramvault.key"
        legacy_key_file = dst.parent / ".memoria.key"
        env_key = (
            master_key
            or os.getenv("ENGRAMVAULT_MASTER_KEY")
            or os.getenv("MEMORIA_MASTER_KEY")
            or ""
        ).strip()
        key_present = bool(env_key or key_file.exists() or legacy_key_file.exists())

        # 4. Atomic replacement + remove stale WAL/SHM sidecars
        tmp_dst = dst.parent / f".{dst.name}.restore.tmp"
        shutil.copy2(src, tmp_dst)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{dst}{suffix}")
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass
        os.replace(tmp_dst, dst)

        # 5. Verify decryption of encrypted settings
        encrypted_rows = [
            (k, v) for k, v in secret_rows if isinstance(v, str) and v.startswith(ENC_PREFIX)
        ]
        undecryptable: List[str] = []
        master_key_warning: Optional[str] = None

        if encrypted_rows:
            if not key_present:
                undecryptable = [k for k, _ in encrypted_rows]
                master_key_warning = (
                    f"Master key missing (.engramvault.key / ENGRAMVAULT_MASTER_KEY): "
                    f"{len(undecryptable)} encrypted setting(s) cannot be decrypted until the original key is restored."
                )
            else:
                cipher = SecretCipher(db_path=dst, master_key=env_key or None)
                for k, v in encrypted_rows:
                    try:
                        cipher.decrypt(v)
                    except SecretDecryptionError:
                        undecryptable.append(k)
                if undecryptable:
                    master_key_warning = (
                        f"Master key mismatch: {len(undecryptable)} encrypted setting(s) "
                        f"({', '.join(undecryptable[:5])}) failed decryption. Restore the matching .engramvault.key."
                    )

        return {
            "status": "success",
            "backup_path": str(src),
            "restored_path": str(dst),
            "safety_snapshot": safety_snapshot,
            "integrity": "ok",
            "encrypted_secrets": len(encrypted_rows),
            "undecryptable_secrets": undecryptable,
            "master_key_ok": len(undecryptable) == 0,
            "master_key_warning": master_key_warning,
        }

    def list_backups(self, backup_dir: Optional[Path | str] = None) -> List[Dict[str, Any]]:
        b_dir = Path(backup_dir) if backup_dir else (self.db_path.parent / "backups")
        if not b_dir.exists():
            return []
        files = sorted(
            b_dir.glob("*.db"),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        out = []
        for f in files:
            st = f.stat()
            out.append(
                {
                    "filename": f.name,
                    "path": str(f.resolve()),
                    "size_bytes": st.st_size,
                    "created_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        return out

    # --- Search & Context ---

    def search_knowledge(
        self,
        query: str,
        limit: int = 15,
        category: Optional[str] = None,
        provider: Optional[str] = None,
        include_historical: bool = False,
    ) -> Dict[str, Any]:
        return self._search.search(query=query, limit=limit, category=category, provider=provider, include_historical=include_historical)

    def build_agent_context(
        self,
        query: Optional[str] = None,
        categories: Optional[Any] = None,
        max_facts: int = 50,
        max_decisions: int = 20,
        blocks: Optional[Any] = None,
        include_all_blocks: bool = False,
    ) -> Dict[str, Any]:
        return self._context.build_agent_context(
            query=query,
            categories=categories,
            max_facts=max_facts,
            max_decisions=max_decisions,
            blocks=blocks,
            include_all_blocks=include_all_blocks,
        )

    def draft_memory_block_updates(
        self,
        label: str,
        limit: int = 20,
        since: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._context.draft_block_updates(label=label, limit=limit, since=since)

    # --- Core Memory Blocks (#37) ---

    def list_memory_blocks(
        self,
        include_inactive: bool = False,
        categories: Optional[Any] = None,
        labels: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        return self._memory_blocks.list_blocks(
            include_inactive=include_inactive,
            categories=categories,
            labels=labels,
        )

    def get_memory_block(self, label: str) -> Optional[Dict[str, Any]]:
        return self._memory_blocks.get_block(label)

    def create_memory_block(
        self,
        label: str,
        title: str,
        content: str = "",
        max_chars: int = 2000,
        category: Optional[str] = None,
        is_active: bool = True,
    ) -> Dict[str, Any]:
        return self._memory_blocks.create_block(
            label=label,
            title=title,
            content=content,
            max_chars=max_chars,
            category=category,
            is_active=is_active,
        )

    def update_memory_block(
        self,
        label: str,
        content: Optional[str] = None,
        title: Optional[str] = None,
        max_chars: Optional[int] = None,
        category: Any = ...,
        is_active: Optional[bool] = None,
        operation: str = "replace",
        reviewer: str = "user",
    ) -> Dict[str, Any]:
        from engramvault.db.repositories.memory_blocks import _UNSET

        eff_cat = _UNSET if category is ... else category
        return self._memory_blocks.update_block(
            label=label,
            content=content,
            title=title,
            max_chars=max_chars,
            category=eff_cat,
            is_active=is_active,
            operation=operation,
            reviewer=reviewer,
        )

    def delete_memory_block(self, label: str) -> bool:
        return self._memory_blocks.delete_block(label)

    # --- Stats & Settings ---

    def get_stats(self) -> Dict[str, int]:
        with self.get_connection() as conn:
            stats = {}
            for table in ("conversations", "messages", "chunks", "entities", "statements", "decisions"):
                stats[table] = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            stats["relations"] = conn.execute(
                "SELECT COUNT(*) AS c FROM statements WHERE object_entity_id IS NOT NULL AND is_current = 1 AND verification_status <> 'REJECTED'"
            ).fetchone()["c"]
            stats["facts"] = conn.execute("SELECT COUNT(*) AS c FROM statements WHERE statement_type = 'FACT'").fetchone()["c"]
            stats["claims"] = conn.execute("SELECT COUNT(*) AS c FROM statements WHERE statement_type = 'CLAIM'").fetchone()["c"]
            stats["pending_verification"] = self.verification.pending_count()
            stats["verified_facts"] = conn.execute("SELECT COUNT(*) FROM statements WHERE statement_type='FACT' AND is_current=1 AND verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT')").fetchone()[0]
            return stats

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self.get_connection() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            raw_val = row["value"]
            if is_secret_setting_key(key) and raw_val:
                try:
                    return self._cipher.decrypt(raw_val)
                except SecretDecryptionError:
                    logger.warning(
                        "Unable to decrypt secret setting '%s' (master key mismatch). Returning default.",
                        key,
                    )
                    return default
            return raw_val

    def set_setting(self, key: str, value: str):
        self.set_settings({key: value})

    def set_settings(self, values: Dict[str, str], *, insert_only: bool = False):
        """Write related settings in one SQLite transaction, encrypting credentials."""
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        rows = [(key, self._cipher.encrypt(value) if is_secret_setting_key(key) and value else value, now_iso)
                for key, value in values.items()]
        conflict = "DO NOTHING" if insert_only else "DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at"
        with self.get_connection() as conn:
            conn.executemany(
                f"INSERT INTO settings (key,value,updated_at) VALUES (?,?,?) ON CONFLICT(key) {conflict}", rows
            )

    def get_all_settings(self, decrypt_secrets: bool = True) -> Dict[str, str]:
        with self.get_connection() as conn:
            out: Dict[str, str] = {}
            for row in conn.execute("SELECT key, value FROM settings").fetchall():
                k = row["key"]
                v = row["value"]
                if decrypt_secrets and is_secret_setting_key(k) and v:
                    try:
                        v = self._cipher.decrypt(v)
                    except SecretDecryptionError:
                        logger.warning("Unable to decrypt secret setting '%s' in get_all_settings", k)
                        v = ""
                out[k] = v
            return out
