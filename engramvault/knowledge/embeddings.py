"""Write-time, query-time, and cached vectorized embedding helpers for the Knowledge Layer (#64, #84)."""

import array
import logging
import math
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engramvault.embedding_space import EMBEDDING_DIM, EmbeddingSpace
from engramvault.search.embeddings import EmbeddingEngine, get_shared_embedding_engine

logger = logging.getLogger("engramvault.knowledge.embeddings")

_EXPECTED_BYTES = EMBEDDING_DIM * 4

try:
    import numpy as np

    HAS_NUMPY = True
except (ImportError, RuntimeError, Exception):
    HAS_NUMPY = False


def get_knowledge_embedder(embedder: Optional[EmbeddingEngine] = None) -> EmbeddingEngine:
    return get_shared_embedding_engine(embedder)


def statement_embedding_text(
    subject: str,
    predicate: str,
    object_value: str,
    notes: Optional[str] = None,
) -> str:
    parts = [subject.strip(), predicate.strip(), object_value.strip()]
    if notes and notes.strip():
        parts.append(notes.strip()[:240])
    return " ".join(p for p in parts if p)


def decision_embedding_text(topic: str, decision_text: str) -> str:
    return " ".join(p for p in (topic.strip(), decision_text.strip()) if p)


def embed_knowledge_text(
    text: str,
    embedder: Optional[EmbeddingEngine] = None,
) -> Tuple[Optional[Any], Optional[str]]:
    """Computes a space-tagged embedding BLOB for a statement or decision; returns (None, None) when degraded."""
    clean = (text or "").strip()
    if not clean:
        return None, None
    try:
        eng = get_knowledge_embedder(embedder)
        blob = eng.embed_to_blob(clean)
        space: Optional[EmbeddingSpace] = getattr(blob, "space", None)
        if blob is not None and space is not None and len(blob) == _EXPECTED_BYTES:
            return blob, space.identity
    except Exception as exc:
        logger.debug("Knowledge layer embedding skipped (degraded fallback): %s", exc)
    return None, None


def blob_to_vector(blob: Optional[bytes]) -> Optional[List[float]]:
    """Unpacks a validated 384-dim little-endian float32 BLOB into a Python list."""
    if not blob or len(blob) != _EXPECTED_BYTES:
        return None
    arr = array.array("f")
    arr.frombytes(blob)
    if not all(math.isfinite(x) for x in arr):
        return None
    return list(arr)


def cosine_with_blob(query_vec: List[float], blob: Optional[bytes]) -> Optional[float]:
    vec = blob_to_vector(blob)
    if vec is None:
        return None
    return float(EmbeddingEngine.cosine_similarity(query_vec, vec))


class KnowledgeVectorCache:
    """
    Thread-safe, epoch- and cross-process-invalidated NumPy vector cache for `statements` and `decisions` (#84).
    Shared by `KnowledgeSearchRepository` and `knowledge/dedup.py` to avoid O(N^2) pure-Python BLOB scans.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self._db_path = db_path
        self._lock = threading.RLock()
        self._epoch = 0
        self._tables: Dict[str, Dict[str, Any]] = {}
        self._conn_data_versions: Dict[int, int] = {}
        self._reloads: Dict[str, int] = {"statements": 0, "decisions": 0}

    @property
    def epoch(self) -> int:
        return self._epoch

    def invalidate(self) -> int:
        with self._lock:
            self._epoch += 1
            return self._epoch

    def _file_sig(self) -> Optional[tuple]:
        if not self._db_path or str(self._db_path) == ":memory:":
            return None
        try:
            st = self._db_path.stat()
            wal = self._db_path.parent / f"{self._db_path.name}-wal"
            if wal.exists():
                wst = wal.stat()
                return (st.st_mtime_ns, st.st_size, wst.st_mtime_ns, wst.st_size)
            return (st.st_mtime_ns, st.st_size, 0, 0)
        except OSError:
            return None

    def _load_table(self, conn: sqlite3.Connection, table: str, space_id: str) -> Dict[str, Any]:
        if table == "statements":
            rows = conn.execute(
                """
                SELECT s.id, s.embedding, s.is_current, s.statement_type,
                       LOWER(COALESCE(e.category, '')) AS cat,
                       LOWER(COALESCE(c.provider, '')) AS prov
                FROM statements s
                LEFT JOIN entities e ON s.entity_id = e.id
                LEFT JOIN conversations c ON s.source_conversation_id = c.id
                WHERE s.embedding IS NOT NULL
                  AND s.embedding_space_id = ?
                  AND s.verification_status <> 'REJECTED'
                """,
                (space_id,),
            ).fetchall()
            valid_blobs = []
            ids: List[str] = []
            meta: List[tuple] = []
            for r in rows:
                blob = r["embedding"]
                if blob and len(blob) == _EXPECTED_BYTES:
                    valid_blobs.append(blob)
                    ids.append(r["id"])
                    meta.append((int(r["is_current"]), str(r["statement_type"]), r["cat"], r["prov"]))
        elif table == "decisions":
            rows = conn.execute(
                """
                SELECT d.id, d.embedding, UPPER(COALESCE(d.status, 'ADOPTED')) AS status,
                       LOWER(COALESCE(c.provider, '')) AS prov
                FROM decisions d
                LEFT JOIN conversations c ON d.source_conversation_id = c.id
                WHERE d.embedding IS NOT NULL
                  AND d.embedding_space_id = ?
                  AND d.verification_status <> 'REJECTED'
                """,
                (space_id,),
            ).fetchall()
            valid_blobs = []
            ids = []
            meta = []
            for r in rows:
                blob = r["embedding"]
                if blob and len(blob) == _EXPECTED_BYTES:
                    valid_blobs.append(blob)
                    ids.append(r["id"])
                    meta.append((r["status"], r["prov"]))
        else:
            raise ValueError(f"Unsupported knowledge vector table: {table}")

        if not valid_blobs:
            return {"ids": [], "meta": [], "matrix": None}

        mat = np.frombuffer(b"".join(valid_blobs), dtype="<f4").reshape((len(valid_blobs), EMBEDDING_DIM))
        finite_mask = np.isfinite(mat).all(axis=1)
        if not finite_mask.all():
            mat = mat[finite_mask]
            ids = [rid for rid, ok in zip(ids, finite_mask) if ok]
            meta = [m for m, ok in zip(meta, finite_mask) if ok]
        return {"ids": ids, "meta": meta, "matrix": mat if len(ids) else None}

    def _ensure_table(self, conn: sqlite3.Connection, table: str, space_id: str) -> Dict[str, Any]:
        conn_id = id(conn)
        data_version = conn.execute("PRAGMA data_version").fetchone()[0]
        file_sig = self._file_sig()
        prev_dv = self._conn_data_versions.get(conn_id)
        external_write = prev_dv is not None and data_version != prev_dv
        if external_write:
            self._tables.clear()
            self._conn_data_versions = {conn_id: data_version}
        else:
            self._conn_data_versions[conn_id] = data_version

        entry = self._tables.get(table)
        if (
            entry is not None
            and entry["epoch"] == self._epoch
            and entry["space_id"] == space_id
            and entry["file_sig"] == file_sig
        ):
            return entry

        loaded = self._load_table(conn, table, space_id)
        self._reloads[table] = self._reloads.get(table, 0) + 1
        entry = {
            **loaded,
            "epoch": self._epoch,
            "space_id": space_id,
            "file_sig": file_sig,
        }
        self._tables[table] = entry
        return entry

    def top_k_ids(
        self,
        conn: sqlite3.Connection,
        table: str,
        space_id: str,
        query_vec: List[float],
        limit: int = 15,
        min_sim: float = 0.0,
        *,
        include_historical: bool = False,
        statement_type: Optional[str] = None,
        category: Optional[str] = None,
        provider: Optional[str] = None,
        status: Optional[str] = None,
        exclude_ids: Optional[set[str]] = None,
    ) -> Optional[List[Tuple[str, float]]]:
        """Returns top-K `(record_id, cosine_similarity)` pairs via NumPy, or None if NumPy is unavailable."""
        if not HAS_NUMPY or not query_vec or not space_id or limit <= 0:
            return None if not HAS_NUMPY else []

        with self._lock:
            entry = self._ensure_table(conn, table, space_id)
            mat = entry["matrix"]
            ids: List[str] = entry["ids"]
            meta: List[tuple] = entry["meta"]
            if mat is None or not ids:
                return []

            cat_low = category.strip().lower() if category else None
            prov_low = provider.strip().lower() if provider else None
            st_upper = statement_type.strip().upper() if statement_type else None
            status_upper = status.strip().upper() if status else None

            if table == "statements":
                eligible = [
                    i
                    for i, (is_curr, stype, cat, prov) in enumerate(meta)
                    if (include_historical or is_curr == 1)
                    and (not st_upper or stype == st_upper)
                    and (not cat_low or cat == cat_low)
                    and (not prov_low or prov == prov_low)
                    and (not exclude_ids or ids[i] not in exclude_ids)
                ]
            else:
                eligible = [
                    i
                    for i, (st, prov) in enumerate(meta)
                    if (not status_upper or st == status_upper)
                    and (not prov_low or prov == prov_low)
                    and (not exclude_ids or ids[i] not in exclude_ids)
                ]

            if not eligible:
                return []

            q_arr = np.asarray(query_vec, dtype=np.float32)
            if len(eligible) == len(ids):
                scores = mat.dot(q_arr)
                idx_map = None
            else:
                idx_arr = np.asarray(eligible, dtype=np.int64)
                scores = mat[idx_arr].dot(q_arr)
                idx_map = idx_arr

            n = len(scores)
            k = min(limit, n)
            if k < n:
                top_pos = np.argpartition(scores, -k)[-k:]
                ordered = top_pos[np.argsort(-scores[top_pos])]
            else:
                ordered = np.argsort(-scores)

            results: List[Tuple[str, float]] = []
            for pos in ordered:
                sim = float(scores[pos])
                if sim >= min_sim:
                    global_i = int(idx_map[pos]) if idx_map is not None else int(pos)
                    results.append((ids[global_i], sim))
            return results

