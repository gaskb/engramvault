"""Conversation, chunk, and enrichment-state persistence."""

import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from engramvault.adapters.base import NormalizedConversation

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

    def insert_with_chunks(
        self,
        conv: NormalizedConversation,
        chunk_texts_with_vectors: List[Tuple[int, str, Optional[bytes]]],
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
                    (msg_id, conv_id, msg.role, msg.text, msg.ts, idx, json.dumps(msg.metadata, ensure_ascii=False)),
                )

            for chunk_idx, (seq_order, chunk_text, vec_blob) in enumerate(chunk_texts_with_vectors):
                chunk_id = str(uuid.uuid4())
                target_msg_id = msg_id_map.get(seq_order, msg_id_map.get(0, conv_id))
                conn.execute(
                    "INSERT INTO chunks (id, message_id, conversation_id, chunk_index, chunk_text, embedding) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (chunk_id, target_msg_id, conv_id, chunk_idx, chunk_text, vec_blob),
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
        """Deletes a conversation by ID, with cascading cleanup of messages, chunks, and FTS."""
        with self._get_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_unenriched(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Returns conversations that have not yet been processed by the batch enricher."""
        sql = """
            SELECT id, provider, title, created_at, metadata_json
            FROM conversations
            WHERE metadata_json IS NULL OR metadata_json NOT LIKE '%"enriched": true%'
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
            WHERE metadata_json IS NULL OR metadata_json NOT LIKE '%"enriched": true%'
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

            meta["enriched"] = True
            meta["enriched_at"] = _utc_now_iso()
            meta["extractor_model"] = model_name
            meta["extracted_count"] = extracted_count

            conn.execute(
                "UPDATE conversations SET metadata_json = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), conv_id),
            )
            conn.commit()
