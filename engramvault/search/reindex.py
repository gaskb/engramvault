"""Resumable, bounded SQLite vector reindex with a cross-process lease."""

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from engramvault.embedding_space import EMBEDDING_DIM, EmbeddingSpace
from engramvault.search.embeddings import EmbeddingEngine

logger = logging.getLogger("engramvault.search.reindex")
LEASE_SECONDS = 180
MISSING = (
    "(embedding_space_id IS NULL OR embedding_space_id<>? OR embedding IS NULL OR length(embedding)<>?)"
)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _counts(conn, space_id: str | None, table: str = "chunks") -> dict:
    if table not in ("chunks", "statements", "decisions"):
        raise ValueError(f"Unsupported embedding table: {table}")
    total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    unknown = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE embedding_space_id IS NULL AND embedding IS NOT NULL"
    ).fetchone()[0]
    missing = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE embedding IS NULL").fetchone()[0]
    compatible = 0
    if space_id:
        compatible = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE embedding_space_id=? AND length(embedding)=?",
            (space_id, EMBEDDING_DIM * 4),
        ).fetchone()[0]
    return {
        "total": total,
        "completed": compatible,
        "pending": total - compatible,
        "unknown": unknown,
        "missing": missing,
    }


def index_status(db: Any, engine: EmbeddingEngine) -> dict:
    space = engine.current_space()
    space_id = space.identity if space else None
    status = engine.get_status()
    with db.get_connection() as conn:
        job = conn.execute("SELECT * FROM embedding_reindex WHERE id=1").fetchone()
        result = {
            **status,
            "index": _counts(conn, space_id, "chunks"),
            "knowledge": {
                "statements": _counts(conn, space_id, "statements"),
                "decisions": _counts(conn, space_id, "decisions"),
            },
            "reindex": None,
        }
        if job:
            record = dict(job)
            target = conn.execute(
                "SELECT descriptor FROM embedding_spaces WHERE id=?", (record["target_space_id"],)
            ).fetchone()
            job_counts: dict[str, Any] = (
                dict(result["index"])
                if space and record["target_space_id"] == space.identity and isinstance(result["index"], dict)
                else _counts(conn, record["target_space_id"])
            )
            failed = conn.execute(
                f"SELECT COUNT(*) FROM embedding_reindex_failures f JOIN chunks c ON c.id=f.chunk_id WHERE f.generation=? AND {MISSING}",
                (record["generation"], record["target_space_id"], EMBEDDING_DIM * 4),
            ).fetchone()[0]
            state = (
                "interrupted"
                if record["state"] == "running" and record["lease_until"] <= time.time()
                else record["state"]
            )
            if state == "completed" and (job_counts["pending"] or (space and space.identity != record["target_space_id"])):
                state = "paused"
            # Compatible chunks and failed chunks are disjoint; report outstanding work separately.
            result["reindex"] = {
                **job_counts,
                "pending": max(0, job_counts["pending"] - failed),
                "failed": failed,
                "state": state,
                "generation": record["generation"],
                "target": json.loads(target[0]) if target else None,
                "active_space_id": record["active_space_id"],
                "target_matches_current": space is not None and record["target_space_id"] == space.identity,
                "updated_at": record["updated_at"],
                "error": record["error"],
            }
    return result


def vector_search_allowed(conn, space_id: str) -> bool:
    row = conn.execute(
        "SELECT target_space_id,active_space_id,state FROM embedding_reindex WHERE id=1"
    ).fetchone()
    return (
        not row
        or row["target_space_id"] != space_id
        or row["state"] == "completed"
        or row["active_space_id"] == space_id
    )


def _acquire(db: Any, space: EmbeddingSpace) -> tuple[str, str] | None:
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute("SELECT * FROM embedding_reindex WHERE id=1").fetchone()
        if job and job["state"] == "running" and job["lease_until"] > time.time():
            return None
        generation = (
            job["generation"]
            if job and job["target_space_id"] == space.identity and job["state"] != "completed"
            else uuid.uuid4().hex
        )
        attempt = uuid.uuid4().hex
        active = job["active_space_id"] if job else None
        if job and job["generation"] != generation:
            conn.execute("DELETE FROM embedding_reindex_failures")
        conn.execute(
            "INSERT OR IGNORE INTO embedding_spaces(id,descriptor) VALUES (?,?)",
            (space.identity, json.dumps(space.as_dict(), sort_keys=True)),
        )
        conn.execute(
            """INSERT INTO embedding_reindex(id,target_space_id,active_space_id,generation,attempt,state,lease_until,updated_at,error)
            VALUES(1,?,?,?,?, 'running',?,?,NULL) ON CONFLICT(id) DO UPDATE SET
            target_space_id=excluded.target_space_id,active_space_id=excluded.active_space_id,generation=excluded.generation,
            attempt=excluded.attempt,state='running',lease_until=excluded.lease_until,updated_at=excluded.updated_at,error=NULL""",
            (space.identity, active, generation, attempt, time.time() + LEASE_SECONDS, _timestamp()),
        )
    db.bump_vector_epoch()
    return generation, attempt


def _next_batch(db: Any, space: EmbeddingSpace, attempt: str, limit: int, after_rowid: int = 0) -> list:
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        lease = conn.execute(
            "UPDATE embedding_reindex SET lease_until=?,updated_at=? WHERE id=1 AND attempt=? AND state='running'",
            (time.time() + LEASE_SECONDS, _timestamp(), attempt),
        )
        if not lease.rowcount:
            raise RuntimeError("reindex_lease_lost")
        return conn.execute(
            f"""SELECT id,chunk_text,c.rowid AS cursor FROM chunks c WHERE {MISSING} AND c.rowid>?
            AND NOT EXISTS(SELECT 1 FROM embedding_reindex_failures f WHERE f.chunk_id=c.id AND f.attempt=?)
            ORDER BY c.rowid LIMIT ?""",
            (space.identity, EMBEDDING_DIM * 4, after_rowid, attempt, limit),
        ).fetchall()


def _save_batch(
    db: Any, space: EmbeddingSpace, generation: str, attempt: str, rows: list, blobs: list
) -> int:
    updated = 0
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        lease = conn.execute(
            "UPDATE embedding_reindex SET lease_until=?,updated_at=? WHERE id=1 AND attempt=? AND state='running'",
            (time.time() + LEASE_SECONDS, _timestamp(), attempt),
        )
        if not lease.rowcount:
            raise RuntimeError("reindex_lease_lost")
        for index, row in enumerate(rows):
            blob = blobs[index] if index < len(blobs) else None
            current = conn.execute(
                "SELECT chunk_text,embedding_space_id,length(embedding) AS size FROM chunks WHERE id=?",
                (row["id"],),
            ).fetchone()
            if not current or current["chunk_text"] != row["chunk_text"]:
                continue
            if current["embedding_space_id"] == space.identity and current["size"] == EMBEDDING_DIM * 4:
                conn.execute("DELETE FROM embedding_reindex_failures WHERE chunk_id=?", (row["id"],))
                continue
            if blob is not None and getattr(blob, "space", None) == space and len(blob) == EMBEDDING_DIM * 4:
                # Explicitly disassociate old provenance before replacing a malformed vector in the same space.
                conn.execute("UPDATE chunks SET embedding_space_id=NULL WHERE id=?", (row["id"],))
                conn.execute(
                    "UPDATE chunks SET embedding=?,embedding_space_id=? WHERE id=?",
                    (blob, space.identity, row["id"]),
                )
                conn.execute("DELETE FROM embedding_reindex_failures WHERE chunk_id=?", (row["id"],))
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO embedding_reindex_failures(chunk_id,generation,attempt,error) VALUES(?,?,?,'embedding_unavailable')
                    ON CONFLICT(chunk_id) DO UPDATE SET generation=excluded.generation,attempt=excluded.attempt,error=excluded.error""",
                    (row["id"], generation, attempt),
                )
    if updated:
        db.bump_vector_epoch()
    return updated


def _finish(db: Any, space: EmbeddingSpace, attempt: str, error: str | None = None) -> str:
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute(
            "SELECT * FROM embedding_reindex WHERE id=1 AND attempt=? AND state='running'", (attempt,)
        ).fetchone()
        if not job:
            return "interrupted"
        counts = _counts(conn, space.identity)
        # New ingest/deletion may change progress while an embedding request is in flight.
        conn.execute(
            "DELETE FROM embedding_reindex_failures WHERE chunk_id IN (SELECT id FROM chunks WHERE embedding_space_id=? AND length(embedding)=?)",
            (space.identity, EMBEDDING_DIM * 4),
        )
        state = "completed" if not counts["pending"] and error is None else "paused"
        conn.execute(
            "UPDATE embedding_reindex SET state=?,lease_until=0,updated_at=?,error=?,active_space_id=? WHERE id=1 AND attempt=?",
            (
                state,
                _timestamp(),
                error,
                space.identity if state == "completed" else job["active_space_id"],
                attempt,
            ),
        )
    db.bump_vector_epoch()
    return state


def reindex_database_embeddings(
    db: Any, engine: EmbeddingEngine, batch_size: int = 500, embed_batch_size: int = 32
) -> dict:
    embed_batch_size = max(1, min(64, int(embed_batch_size)))
    batch_size = max(1, min(int(batch_size), 500, embed_batch_size * 4))
    space = engine.resolve_target_space()
    if space is None:
        return {
            "status": "degraded",
            "reindexed_chunks": 0,
            "engine": engine.get_status(),
            "index_status": index_status(db, engine),
        }
    lease = _acquire(db, space)
    if lease is None:
        return {
            "status": "running",
            "reindexed_chunks": 0,
            "engine": engine.get_status(),
            "index_status": index_status(db, engine),
        }
    generation, attempt = lease
    updated = 0
    error = None
    try:
        # A stable pass is naturally bounded by the initial number of missing rows. New arrivals
        # are included if possible; otherwise the next resume finds them without resetting progress.
        with db.get_connection() as conn:
            max_batches = (_counts(conn, space.identity)["pending"] + batch_size - 1) // batch_size + 1
        cursor = 0
        for _ in range(max_batches):
            rows = _next_batch(db, space, attempt, batch_size, cursor)
            if not rows:
                break
            cursor = rows[-1]["cursor"]
            unique_texts = list(dict.fromkeys(row["chunk_text"] for row in rows))
            unique_blobs = engine.embed_batch_to_blobs(unique_texts, batch_size=embed_batch_size)
            by_text = dict(zip(unique_texts, unique_blobs))
            blobs = [by_text.get(row["chunk_text"]) for row in rows]
            updated += _save_batch(db, space, generation, attempt, rows, blobs)
            # Repeated provider failures should pause rather than hammer a failing backend.
            if rows and not any(getattr(blob, "space", None) == space for blob in blobs):
                error = "embedding_unavailable"
                break
    except Exception as exc:
        error = type(exc).__name__
        logger.warning("Embedding reindex paused (%s)", error)
    state = _finish(db, space, attempt, error)
    knowledge_stats = (
        reindex_knowledge_layer(db, engine, batch_size=embed_batch_size)
        if state == "completed"
        else {"statements": 0, "decisions": 0}
    )
    return {
        "status": "success" if state == "completed" else state,
        "reindexed_chunks": updated,
        "reindexed_statements": knowledge_stats["statements"],
        "reindexed_decisions": knowledge_stats["decisions"],
        "engine": engine.get_status(),
        "index_status": index_status(db, engine),
    }


def reindex_knowledge_layer(
    db: Any, engine: EmbeddingEngine, batch_size: int = 64
) -> dict:
    """Backfills embeddings and embedding_space_id for statements and decisions (#64)."""
    from engramvault.knowledge.embeddings import decision_embedding_text, statement_embedding_text

    space = engine.resolve_target_space()
    if space is None:
        return {"statements": 0, "decisions": 0}

    with db.get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
            (space.identity, json.dumps(space.as_dict(), sort_keys=True)),
        )
        conn.commit()

    stmt_updated = _reindex_knowledge_table(
        db=db,
        engine=engine,
        space=space,
        table="statements",
        select_sql=(
            f"SELECT id, subject, predicate, object, notes FROM statements WHERE {MISSING}"
        ),
        text_fn=lambda r: statement_embedding_text(r["subject"], r["predicate"], r["object"], r["notes"]),
        batch_size=batch_size,
    )
    dec_updated = _reindex_knowledge_table(
        db=db,
        engine=engine,
        space=space,
        table="decisions",
        select_sql=f"SELECT id, topic, decision_text FROM decisions WHERE {MISSING}",
        text_fn=lambda r: decision_embedding_text(r["topic"], r["decision_text"]),
        batch_size=batch_size,
    )
    return {"statements": stmt_updated, "decisions": dec_updated}


def _reindex_knowledge_table(
    db: Any,
    engine: EmbeddingEngine,
    space: EmbeddingSpace,
    table: str,
    select_sql: str,
    text_fn: Any,
    batch_size: int = 64,
) -> int:
    with db.get_connection() as conn:
        rows = [
            dict(r)
            for r in conn.execute(select_sql, (space.identity, EMBEDDING_DIM * 4)).fetchall()
        ]
    if not rows:
        return 0
    updated = 0
    for idx in range(0, len(rows), batch_size):
        chunk = rows[idx : idx + batch_size]
        texts = [text_fn(r) for r in chunk]
        blobs = engine.embed_batch_to_blobs(texts, batch_size=batch_size)
        pairs = []
        for row, blob in zip(chunk, blobs):
            if blob is not None and getattr(blob, "space", None) == space and len(blob) == EMBEDDING_DIM * 4:
                pairs.append((bytes(blob), space.identity, row["id"]))
        if pairs:
            with db.get_connection() as conn:
                conn.executemany(
                    f"UPDATE {table} SET embedding = ?, embedding_space_id = ? WHERE id = ?",
                    pairs,
                )
                conn.commit()
            updated += len(pairs)
            if hasattr(db, "bump_knowledge_vector_epoch"):
                db.bump_knowledge_vector_epoch()
    return updated
