"""Conversation, chunk, and enrichment-state persistence."""

import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from engramvault.adapters.base import NormalizedConversation
from engramvault.embedding_space import register_embedding

logger = logging.getLogger("engramvault.db.conversations")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ConversationRepository:
    """Manages conversations, messages, chunks, and enrichment status."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def exists_by_hash(self, content_hash: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT 1 FROM conversations WHERE content_hash = ? LIMIT 1",
                (content_hash,),
            )
            return cur.fetchone() is not None

    def get_by_external_ref(self, provider: str, external_ref: str) -> Optional[Dict[str, Any]]:
        """Finds an existing conversation by (provider, external_ref) when external_ref is non-empty."""
        ext = (external_ref or "").strip()
        prov = (provider or "").strip()
        if not ext or not prov:
            return None
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT * FROM conversations WHERE provider = ? AND external_ref = ? ORDER BY created_at DESC LIMIT 1",
                (prov, ext),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    @staticmethod
    def _mark_changed_evidence_disputed(
        conn: sqlite3.Connection, conv_id: str, message_ids: List[str]
    ) -> None:
        """Never leave a verified assertion linked to silently changed source text."""
        timestamp = _utc_now_iso()
        for kind, table in (("statement", "statements"), ("decision", "decisions")):
            # Chunk the IN lists to stay within SQLite parameter limits on older installations.
            for start in range(0, max(1, len(message_ids)), 500):
                ids = message_ids[start : start + 500]
                placeholders = ",".join("?" for _ in ids) or "NULL"
                rows = conn.execute(
                    f"""SELECT id, verification_status FROM {table}
                    WHERE verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT')
                    AND (source_message_id IN ({placeholders}) OR (source_conversation_id=? AND source_message_id IS NULL))""",
                    (*ids, conv_id),
                ).fetchall()
                for row in rows:
                    if kind == "statement":
                        conn.execute(
                            "UPDATE statements SET verification_status='DISPUTED', verified_at=NULL, verified_by=NULL, conflict_json=? WHERE id=?",
                            (
                                json.dumps(
                                    {
                                        "has_conflict": True,
                                        "conflict_type": "SOURCE_CHANGED",
                                        "explanation": "Original source message changed or was removed; review the evidence",
                                    }
                                ),
                                row["id"],
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE decisions SET verification_status='DISPUTED', verified_at=NULL, verified_by=NULL WHERE id=?",
                            (row["id"],),
                        )
                    conn.execute(
                        """INSERT INTO verification_events(record_kind,record_id,action,reviewer,reviewed_at,previous_status,resulting_status)
                        VALUES(?,?,'source_changed','sync',?,?,'DISPUTED')""",
                        (kind, row["id"], timestamp, row["verification_status"]),
                    )

    def update_with_chunks(
        self,
        conv_id: str,
        conv: NormalizedConversation,
        chunk_texts_with_vectors: Sequence[Tuple[int, str, Optional[bytes]]],
        append_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Atomically updates an existing conversation in-place when new messages arrive.
        Preserves existing message IDs by sequence_order so foreign keys in statements/decisions remain intact.
        """
        content_hash = conv.compute_hash()
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("SELECT metadata_json FROM conversations WHERE id = ?", (conv_id,))
            c_row = cur.fetchone()
            merged_meta: Dict[str, Any] = {}
            if c_row and c_row["metadata_json"]:
                try:
                    merged_meta = json.loads(c_row["metadata_json"])
                except Exception:
                    merged_meta = {}
            if conv.metadata:
                merged_meta.update(conv.metadata)

            existing_msgs = conn.execute(
                "SELECT id, sequence_order, role, content FROM messages WHERE conversation_id = ? ORDER BY sequence_order ASC",
                (conv_id,),
            ).fetchall()
            prev_count = len(existing_msgs)
            existing_by_seq = {int(r["sequence_order"]): r["id"] for r in existing_msgs}
            changed_ids = [
                r["id"]
                for r in existing_msgs
                if int(r["sequence_order"]) >= len(conv.messages)
                or r["role"] != conv.messages[int(r["sequence_order"])].role
                or r["content"] != conv.messages[int(r["sequence_order"])].text
            ]
            if changed_ids and append_only:
                raise ValueError(
                    "Agent uploads may append to existing conversations but cannot modify or remove evidence"
                )
            if changed_ids:
                self._mark_changed_evidence_disputed(conn, conv_id, changed_ids)

            # Re-queue enriched conversations when new turns are appended or history changes (#80)
            if changed_ids:
                merged_meta.pop("enriched", None)
                if "enriched_message_count" in merged_meta:
                    merged_meta["enriched_message_count"] = 0
            elif merged_meta.get("enriched") and len(conv.messages) > prev_count:
                merged_meta.setdefault("enriched_message_count", prev_count)
                merged_meta.pop("enriched", None)

            conn.execute(
                "UPDATE conversations SET title = ?, content_hash = ?, metadata_json = ? WHERE id = ?",
                (
                    conv.title,
                    content_hash,
                    json.dumps(merged_meta, ensure_ascii=False),
                    conv_id,
                ),
            )

            msg_id_map: Dict[int, str] = {}
            for idx, msg in enumerate(conv.messages):
                if idx in existing_by_seq:
                    msg_id = existing_by_seq[idx]
                    if not append_only:
                        conn.execute(
                            "UPDATE messages SET role = ?, content = ?, ts = ?, metadata_json = ? WHERE id = ?",
                            (
                                msg.role,
                                msg.text,
                                msg.ts,
                                json.dumps(msg.metadata, ensure_ascii=False),
                                msg_id,
                            ),
                        )
                else:
                    msg_id = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO messages (id, conversation_id, role, content, ts, sequence_order, metadata_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            msg_id,
                            conv_id,
                            msg.role,
                            msg.text,
                            msg.ts,
                            idx,
                            json.dumps(msg.metadata, ensure_ascii=False),
                        ),
                    )
                msg_id_map[idx] = msg_id

            if len(conv.messages) < prev_count:
                conn.execute(
                    "DELETE FROM messages WHERE conversation_id = ? AND sequence_order >= ?",
                    (conv_id, len(conv.messages)),
                )

            existing_chunk_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(MAX(chunk_index), -1) AS max_idx FROM chunks WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
            existing_chunk_count = int(existing_chunk_row["cnt"])
            max_chunk_idx = int(existing_chunk_row["max_idx"])

            # Incremental append (#54): preserve unchanged prefix chunks/embeddings without rewriting them.
            incremental = (
                not changed_ids
                and len(conv.messages) >= prev_count
                and (prev_count == 0 or existing_chunk_count > 0)
            )
            chunks_added = 0
            if incremental:
                new_chunks = [
                    item for item in chunk_texts_with_vectors if item[0] >= prev_count
                ]
                for offset, (seq_order, chunk_text, vec_blob) in enumerate(new_chunks):
                    chunk_id = str(uuid.uuid4())
                    target_msg_id = msg_id_map.get(seq_order, msg_id_map.get(0, conv_id))
                    conn.execute(
                        "INSERT INTO chunks (id, message_id, conversation_id, chunk_index, chunk_text, embedding, embedding_space_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            chunk_id,
                            target_msg_id,
                            conv_id,
                            max_chunk_idx + 1 + offset,
                            chunk_text,
                            vec_blob,
                            register_embedding(conn, vec_blob),
                        ),
                    )
                chunks_added = len(new_chunks)
            else:
                conn.execute("DELETE FROM chunks WHERE conversation_id = ?", (conv_id,))
                for chunk_idx, (seq_order, chunk_text, vec_blob) in enumerate(chunk_texts_with_vectors):
                    chunk_id = str(uuid.uuid4())
                    target_msg_id = msg_id_map.get(seq_order, msg_id_map.get(0, conv_id))
                    conn.execute(
                        "INSERT INTO chunks (id, message_id, conversation_id, chunk_index, chunk_text, embedding, embedding_space_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (chunk_id, target_msg_id, conv_id, chunk_idx, chunk_text, vec_blob, register_embedding(conn, vec_blob)),
                    )
                chunks_added = len(chunk_texts_with_vectors)

            conn.commit()
            return {
                "id": conv_id,
                "previous_message_count": prev_count,
                "incremental": incremental,
                "chunks_added": chunks_added,
            }

    def deduplicate_by_external_ref(self) -> Dict[str, int]:
        """
        Merges duplicate conversations sharing the same (provider, external_ref).
        Keeps the snapshot with the most messages (latest created_at as tie-breaker),
        reassigns statements and decisions to the kept conversation, and deletes obsolete snapshots.
        """
        groups_merged = 0
        convs_deleted = 0
        stmts_reassigned = 0
        decs_reassigned = 0

        with self._get_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            dup_groups = conn.execute(
                """
                SELECT provider, external_ref, COUNT(*) AS cnt
                FROM conversations
                WHERE external_ref IS NOT NULL AND TRIM(external_ref) != ''
                GROUP BY provider, external_ref
                HAVING COUNT(*) > 1
                """
            ).fetchall()

            for grp in dup_groups:
                prov = grp["provider"]
                ext_ref = grp["external_ref"]
                rows = conn.execute(
                    """
                    SELECT c.id, c.created_at, c.metadata_json,
                           (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS msg_cnt,
                           (SELECT COUNT(*) FROM chunks k WHERE k.conversation_id = c.id) AS chunk_cnt
                    FROM conversations c
                    WHERE c.provider = ? AND c.external_ref = ?
                    ORDER BY msg_cnt DESC, chunk_cnt DESC, c.created_at DESC, c.rowid DESC
                    """,
                    (prov, ext_ref),
                ).fetchall()

                if len(rows) < 2:
                    continue

                keep_row = rows[0]
                keep_id = keep_row["id"]
                dup_ids = [r["id"] for r in rows[1:]]

                keep_msgs = conn.execute(
                    "SELECT sequence_order, id FROM messages WHERE conversation_id = ? ORDER BY sequence_order ASC",
                    (keep_id,),
                ).fetchall()
                keep_msg_by_seq = {int(r["sequence_order"]): r["id"] for r in keep_msgs}
                first_keep_msg_id = keep_msgs[0]["id"] if keep_msgs else None

                for dup_id in dup_ids:
                    dup_msgs = conn.execute(
                        "SELECT id, sequence_order FROM messages WHERE conversation_id = ?",
                        (dup_id,),
                    ).fetchall()
                    dup_seq_by_msg_id = {r["id"]: int(r["sequence_order"]) for r in dup_msgs}

                    for table_name in ("statements", "decisions"):
                        rows_to_move = conn.execute(
                            f"SELECT id, source_message_id FROM {table_name} WHERE source_conversation_id = ?",
                            (dup_id,),
                        ).fetchall()
                        for rec in rows_to_move:
                            orig_msg_id = rec["source_message_id"]
                            orig_seq = dup_seq_by_msg_id.get(orig_msg_id) if orig_msg_id else None
                            mapped_msg_id = (
                                keep_msg_by_seq.get(orig_seq)
                                if orig_seq is not None
                                else None
                            )
                            target_msg_id = mapped_msg_id or first_keep_msg_id
                            cur_u = conn.execute(
                                f"UPDATE {table_name} SET source_conversation_id = ?, source_message_id = ? WHERE id = ?",
                                (keep_id, target_msg_id, rec["id"]),
                            )
                            if table_name == "statements":
                                stmts_reassigned += max(0, cur_u.rowcount)
                            else:
                                decs_reassigned += max(0, cur_u.rowcount)

                    del_cur = conn.execute("DELETE FROM conversations WHERE id = ?", (dup_id,))
                    convs_deleted += max(0, del_cur.rowcount)

                groups_merged += 1

            conn.commit()

        return {
            "groups_merged": groups_merged,
            "conversations_deleted": convs_deleted,
            "statements_reassigned": stmts_reassigned,
            "decisions_reassigned": decs_reassigned,
        }

    def insert_with_chunks(
        self,
        conv: NormalizedConversation,
        chunk_texts_with_vectors: Sequence[Tuple[int, str, Optional[bytes]]],
    ) -> str:
        """Atomically inserts a normalized conversation, its messages, and its chunks."""
        conv_id = str(uuid.uuid4())
        content_hash = conv.compute_hash()

        with self._get_connection() as conn:
            conn.execute(
                "INSERT INTO conversations (id, provider, external_ref, title, created_at, content_hash, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    conv_id,
                    conv.assistant,
                    conv.external_ref,
                    conv.title,
                    conv.date,
                    content_hash,
                    json.dumps(conv.metadata, ensure_ascii=False),
                ),
            )

            msg_id_map: Dict[int, str] = {}
            for idx, msg in enumerate(conv.messages):
                msg_id = str(uuid.uuid4())
                msg_id_map[idx] = msg_id
                conn.execute(
                    "INSERT INTO messages (id, conversation_id, role, content, ts, sequence_order, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        msg_id,
                        conv_id,
                        msg.role,
                        msg.text,
                        msg.ts,
                        idx,
                        json.dumps(msg.metadata, ensure_ascii=False),
                    ),
                )

            for chunk_idx, (seq_order, chunk_text, vec_blob) in enumerate(chunk_texts_with_vectors):
                chunk_id = str(uuid.uuid4())
                target_msg_id = msg_id_map.get(seq_order, msg_id_map.get(0, conv_id))
                conn.execute(
                    "INSERT INTO chunks (id, message_id, conversation_id, chunk_index, chunk_text, embedding, embedding_space_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (chunk_id, target_msg_id, conv_id, chunk_idx, chunk_text, vec_blob, register_embedding(conn, vec_blob)),
                )

            conn.commit()
            return conv_id

    def get(self, conv_id: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,))
            c_row = cur.fetchone()
            if not c_row:
                return None

            conv_dict = dict(c_row)
            m_cur = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY sequence_order ASC",
                (conv_id,),
            )
            conv_dict["messages"] = [dict(r) for r in m_cur.fetchall()]
            return conv_dict

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        provider: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            where_clauses = []
            params: List[Any] = []

            if provider:
                where_clauses.append("c.provider = ?")
                params.append(provider)

            like_pattern = ""
            if query and query.strip():
                clean_q = query.strip()
                like_pattern = f"%{clean_q}%"
                fts_terms = re.findall(r"\b[\w\-\.]{2,}\b", clean_q)
                fts_query = " OR ".join(
                    [f'"{t.replace(chr(34), "").replace(chr(39), "")}"*' for t in fts_terms if t]
                )

                if fts_query:
                    where_clauses.append(
                        """(
                            c.title LIKE ? OR c.external_ref LIKE ?
                            OR c.id IN (
                                SELECT k.conversation_id
                                FROM chunks_fts f
                                JOIN chunks k ON f.rowid = k.rowid
                                WHERE chunks_fts MATCH ?
                            )
                        )"""
                    )
                    params.extend([like_pattern, like_pattern, fts_query])
                else:
                    where_clauses.append("(c.title LIKE ? OR c.external_ref LIKE ?)")
                    params.extend([like_pattern, like_pattern])

            where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            sql = f"""
                SELECT c.id, c.provider, c.external_ref, c.title, c.created_at
                FROM conversations c
                {where_sql}
                ORDER BY c.created_at DESC
                LIMIT ? OFFSET ?
            """
            params.extend([limit, offset])

            try:
                cur = conn.execute(sql, params)
                return [dict(r) for r in cur.fetchall()]
            except sqlite3.OperationalError as exc:
                logger.warning("FTS search fallback to LIKE in list_conversations: %s", exc)
                fb_where = []
                fb_params: List[Any] = []
                if provider:
                    fb_where.append("c.provider = ?")
                    fb_params.append(provider)
                if query and query.strip():
                    fb_where.append("(c.title LIKE ? OR c.external_ref LIKE ?)")
                    fb_params.extend([like_pattern, like_pattern])
                fb_sql = f"""
                    SELECT c.id, c.provider, c.external_ref, c.title, c.created_at
                    FROM conversations c
                    {("WHERE " + " AND ".join(fb_where)) if fb_where else ""}
                    ORDER BY c.created_at DESC
                    LIMIT ? OFFSET ?
                """
                fb_params.extend([limit, offset])
                cur = conn.execute(fb_sql, fb_params)
                return [dict(r) for r in cur.fetchall()]

    def delete(self, conv_id: str) -> bool:
        """Deletes a conversation by ID, with cascading cleanup of messages, chunks, FTS, and source excerpts."""
        with self._get_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("BEGIN IMMEDIATE")
            message_ids = [row[0] for row in conn.execute("SELECT id FROM messages WHERE conversation_id=?", (conv_id,))]
            self._mark_changed_evidence_disputed(conn, conv_id, message_ids)
            # Clear stored source excerpts on intentional conversation deletion (#54 privacy semantics).
            for table in ("statements", "decisions"):
                conn.execute(f"UPDATE {table} SET source_excerpt = NULL WHERE source_conversation_id = ?", (conv_id,))
                for start in range(0, len(message_ids), 500):
                    ids = message_ids[start : start + 500]
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(
                        f"UPDATE {table} SET source_excerpt = NULL WHERE source_message_id IN ({placeholders})",
                        ids,
                    )
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_unenriched(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Returns conversations that have not yet been processed by the batch enricher."""
        sql = """
            SELECT id, provider, title, created_at, metadata_json
            FROM conversations
            WHERE metadata_json IS NULL
               OR CASE
                    WHEN json_valid(metadata_json) THEN COALESCE(json_extract(metadata_json, '$.enriched'), 0)
                    ELSE 0
                  END != 1
            ORDER BY created_at DESC
        """
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._get_connection() as conn:
            cur = conn.execute(sql)
            return [dict(r) for r in cur.fetchall()]

    def count_unenriched(self) -> int:
        """Returns the total count of conversations not yet processed by the batch enricher."""
        sql = """
            SELECT COUNT(*) AS cnt
            FROM conversations
            WHERE metadata_json IS NULL
               OR CASE
                    WHEN json_valid(metadata_json) THEN COALESCE(json_extract(metadata_json, '$.enriched'), 0)
                    ELSE 0
                  END != 1
        """
        with self._get_connection() as conn:
            cur = conn.execute(sql)
            row = cur.fetchone()
            return int(row["cnt"] if row else 0)

    def mark_enriched(self, conv_id: str, model_name: str, extracted_count: int) -> None:
        with self._get_connection() as conn:
            cur = conn.execute("SELECT metadata_json FROM conversations WHERE id = ?", (conv_id,))
            row = cur.fetchone()
            meta = {}
            if row and row["metadata_json"]:
                try:
                    meta = json.loads(row["metadata_json"])
                except Exception as exc:
                    logger.debug("Invalid metadata_json for conversation %s: %s", conv_id, exc)

            msg_cnt_row = conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE conversation_id = ?", (conv_id,)
            ).fetchone()
            msg_count = int(msg_cnt_row["c"] if msg_cnt_row else 0)

            meta["enriched"] = True
            meta["enriched_at"] = _utc_now_iso()
            meta["extractor_model"] = model_name
            meta["extracted_count"] = extracted_count
            meta["enriched_message_count"] = msg_count

            conn.execute(
                "UPDATE conversations SET metadata_json = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), conv_id),
            )
            conn.commit()
