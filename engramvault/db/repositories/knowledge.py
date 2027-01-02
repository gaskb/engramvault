"""Entities, statements (FACT/CLAIM), decisions, and timeline repository."""

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.verification import TRUSTED_STATES, trusted_fact_sql

_CANONICAL_CATEGORY_MAP = {
    "infrastruttura": "homelab_infra",
    "homelab": "homelab_infra",
    "homelab_infra": "homelab_infra",
    "homelab_and_infra": "homelab_infra",
    "hardware": "hardware_pc",
    "hardware_pc": "hardware_pc",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_MAX_SOURCE_EXCERPT_CHARS = 500


def _resolve_source_excerpt(
    conn: sqlite3.Connection,
    explicit_excerpt: Optional[str],
    source_message_id: Optional[str],
) -> Optional[str]:
    if explicit_excerpt is not None and explicit_excerpt.strip():
        return explicit_excerpt.strip()[:_MAX_SOURCE_EXCERPT_CHARS]
    if source_message_id:
        row = conn.execute(
            "SELECT content FROM messages WHERE id = ?", (source_message_id,)
        ).fetchone()
        if row and row["content"] and row["content"].strip():
            return row["content"].strip()[:_MAX_SOURCE_EXCERPT_CHARS]
    return None


def _row_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d.pop("embedding", None)
    return d


class KnowledgeRepository:
    """Manages entities, epistemic statements, decisions, and timeline."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def upsert_entity(self, name: str, category: str = "general") -> str:
        norm_name = name.strip().lower()
        clean_cat = re.sub(r"[^a-z0-9_]+", "_", (category or "general").strip().lower()).strip("_") or "general"
        clean_cat = _CANONICAL_CATEGORY_MAP.get(clean_cat, clean_cat)

        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "SELECT id, category FROM entities WHERE normalized_name = ?",
                (norm_name,),
            )
            row = cur.fetchone()
            if row:
                entity_id = row["id"]
                current_cat = (row["category"] or "").strip().lower()
                if current_cat in ("general", "", "none") and clean_cat not in ("general", "", "none"):
                    conn.execute("UPDATE entities SET category = ? WHERE id = ?", (clean_cat, entity_id))
                    conn.commit()
                return entity_id

            entity_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO entities (id, name, category, normalized_name, created_at) VALUES (?, ?, ?, ?, ?)",
                (entity_id, name.strip(), clean_cat, norm_name, _utc_now_iso()),
            )
            conn.commit()
            return entity_id

    def insert_statement(self, stmt: StatementRecord, deduplicate: bool = False) -> str:
        from engramvault.db.repositories.verification import VerificationRepository

        stmt_id = stmt.id or str(uuid.uuid4())
        verification = stmt.verification_status
        if verification is None:
            if stmt.conflict_json:
                verification = "DISPUTED"
            elif stmt.author == "user" and stmt.statement_type == "FACT" and not stmt.source_conversation_id:
                verification = "USER_CONFIRMED"
            else:
                verification = "PENDING"
        verified_at = (stmt.verified_at or _utc_now_iso()) if verification in TRUSTED_STATES else None
        verified_by = (stmt.verified_by or stmt.author) if verified_at else None
        sql = (
            "INSERT INTO statements (id, entity_id, object_entity_id, statement_type, subject, predicate, object, author, "
            "confidence, source_message_id, source_conversation_id, valid_from, valid_until, is_current, "
            "supersedes_id, notes, conflict_json, verification_status, verified_at, verified_by, embedding, embedding_space_id, source_excerpt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        # Compute embedding outside SQLite BEGIN IMMEDIATE write lock (#71)
        emb_blob = bytes(stmt.embedding) if stmt.embedding is not None else None
        emb_space_id = stmt.embedding_space_id
        space_obj = getattr(stmt.embedding, "space", None)
        if emb_blob is None:
            from engramvault.knowledge.embeddings import embed_knowledge_text, statement_embedding_text

            auto_blob, auto_space = embed_knowledge_text(
                statement_embedding_text(stmt.subject, stmt.predicate, stmt.object, stmt.notes)
            )
            if auto_blob is not None and auto_space:
                emb_blob = bytes(auto_blob)
                emb_space_id = auto_space
                space_obj = getattr(auto_blob, "space", None)

        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if deduplicate:
                existing = conn.execute("""SELECT id FROM statements WHERE statement_type=? AND is_current=1
                    AND verification_status<>'REJECTED' AND LOWER(subject)=LOWER(?) AND LOWER(predicate)=LOWER(?)
                    AND LOWER(object)=LOWER(?) ORDER BY CASE WHEN verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT') THEN 0 ELSE 1 END LIMIT 1""", (stmt.statement_type, stmt.subject, stmt.predicate, stmt.object)).fetchone()
                if existing:
                    if verification not in TRUSTED_STATES or conn.execute("SELECT verification_status FROM statements WHERE id=?", (existing["id"],)).fetchone()[0] in TRUSTED_STATES:
                        return existing["id"]
            obj_entity_id = stmt.object_entity_id
            if obj_entity_id is None and stmt.object and len(stmt.object.strip()) >= 2:
                ent_match = conn.execute(
                    "SELECT id FROM entities WHERE normalized_name = ? LIMIT 1",
                    (stmt.object.strip().lower(),),
                ).fetchone()
                if ent_match and ent_match["id"] != stmt.entity_id:
                    obj_entity_id = ent_match["id"]
            if emb_blob is not None and emb_space_id and space_obj is not None:
                import json as _json

                conn.execute(
                    "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
                    (emb_space_id, _json.dumps(space_obj.as_dict(), sort_keys=True)),
                )
            source_excerpt = _resolve_source_excerpt(conn, stmt.source_excerpt, stmt.source_message_id)
            conn.execute(
                sql,
                (
                    stmt_id, stmt.entity_id, obj_entity_id, stmt.statement_type, stmt.subject, stmt.predicate, stmt.object,
                    stmt.author, stmt.confidence, stmt.source_message_id, stmt.source_conversation_id,
                    stmt.valid_from, stmt.valid_until, stmt.is_current, stmt.supersedes_id, stmt.notes,
                    stmt.conflict_json, verification, verified_at, verified_by, emb_blob, emb_space_id, source_excerpt,
                ),
            )
            if verification in TRUSTED_STATES and stmt.statement_type == "FACT" and stmt.is_current:
                row = dict(conn.execute("SELECT * FROM statements WHERE id=?", (stmt_id,)).fetchone())
                try:
                    predecessor = VerificationRepository._supersede(conn, row, stmt.valid_from or _utc_now_iso(), verification == "SOURCE_VERIFIED")
                except ValueError:
                    conn.execute("UPDATE statements SET verification_status='DISPUTED', verified_at=NULL, verified_by=NULL WHERE id=?", (stmt_id,))
                else:
                    if predecessor:
                        conn.execute("UPDATE statements SET supersedes_id=? WHERE id=?", (predecessor, stmt_id))
            conn.commit()
            return stmt_id

    def invalidate_statement(self, stmt_id: str, valid_until: str, supersedes_id: Optional[str] = None) -> None:
        with self._get_connection() as conn:
            conn.execute("UPDATE statements SET is_current = 0, valid_until = ? WHERE id = ?", (valid_until, stmt_id))
            conn.commit()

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
        """Non-destructively invalidates an active statement (attribute or graph edge) with safe disambiguation (#36, #68)."""
        sid = (statement_id or "").strip()
        subj = (subject or "").strip()
        pred = (predicate or "").strip()
        obj = (object_value or "").strip()
        if not sid and not (subj and pred):
            raise ValueError("Specify either statement_id or both subject and predicate")

        now_iso = _utc_now_iso()
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if sid:
                matches = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, subject, predicate, object, notes, is_current, verification_status "
                        "FROM statements WHERE id = ? AND is_current = 1",
                        (sid,),
                    ).fetchall()
                ]
            else:
                sql = (
                    "SELECT id, subject, predicate, object, notes, is_current, verification_status "
                    "FROM statements "
                    "WHERE is_current = 1 AND verification_status <> 'REJECTED' "
                    "AND LOWER(subject) = LOWER(?) AND LOWER(predicate) = LOWER(?)"
                )
                params: List[Any] = [subj, pred]
                if obj:
                    sql += " AND LOWER(object) = LOWER(?)"
                    params.append(obj)
                matches = [dict(r) for r in conn.execute(sql, params).fetchall()]

            if not matches:
                conn.commit()
                return {"status": "not_found", "message": "No active matching statement found"}

            if len(matches) > 1:
                conn.commit()
                return {
                    "status": "ambiguous",
                    "message": "Multiple active statements match; specify statement_id or object_value",
                    "candidates": [
                        {
                            "id": m["id"],
                            "subject": m["subject"],
                            "predicate": m["predicate"],
                            "object": m["object"],
                        }
                        for m in matches
                    ],
                }

            target = matches[0]
            prev_status = target.get("verification_status") or "PENDING"
            if prev_status in TRUSTED_STATES and not allow_trusted_invalidation:
                conn.commit()
                raise PermissionError(
                    "Invalidating a verified statement requires memory:curate authorization"
                )

            existing_notes = (target.get("notes") or "").strip()
            clean_reason = (reason or "").strip()
            new_notes: Optional[str]
            if clean_reason:
                new_notes = f"{existing_notes} | Forgotten: {clean_reason}" if existing_notes else f"Forgotten: {clean_reason}"
            else:
                new_notes = existing_notes or None

            conn.execute(
                "UPDATE statements SET is_current = 0, valid_until = ?, notes = ? WHERE id = ?",
                (now_iso, new_notes, target["id"]),
            )
            conn.execute(
                """INSERT INTO verification_events(
                    record_kind, record_id, action, reviewer, reviewed_at, previous_status, resulting_status
                ) VALUES ('statement', ?, 'forget', ?, ?, ?, ?)""",
                (target["id"], reviewer, now_iso, prev_status, prev_status),
            )
            conn.commit()
            return {
                "status": "forgotten",
                "id": target["id"],
                "subject": target["subject"],
                "predicate": target["predicate"],
                "object": target["object"],
                "valid_until": now_iso,
            }

    def insert_decision(self, dec: DecisionRecord, deduplicate: bool = False) -> str:
        dec_id = dec.id or str(uuid.uuid4())
        verification = dec.verification_status or ("USER_CONFIRMED" if dec.author == "user" and not dec.source_conversation_id else "PENDING")
        verified_at = (dec.verified_at or _utc_now_iso()) if verification in TRUSTED_STATES else None
        verified_by = (dec.verified_by or dec.author) if verified_at else None
        sql = (
            "INSERT INTO decisions (id, topic, decision_text, status, decided_at, source_message_id, "
            "source_conversation_id, author, verification_status, verified_at, verified_by, embedding, embedding_space_id, source_excerpt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        # Compute embedding outside SQLite BEGIN IMMEDIATE write lock (#71)
        emb_blob = bytes(dec.embedding) if dec.embedding is not None else None
        emb_space_id = dec.embedding_space_id
        space_obj = getattr(dec.embedding, "space", None)
        if emb_blob is None:
            from engramvault.knowledge.embeddings import decision_embedding_text, embed_knowledge_text

            auto_blob, auto_space = embed_knowledge_text(
                decision_embedding_text(dec.topic, dec.decision_text)
            )
            if auto_blob is not None and auto_space:
                emb_blob = bytes(auto_blob)
                emb_space_id = auto_space
                space_obj = getattr(auto_blob, "space", None)

        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if deduplicate:
                existing = conn.execute("""SELECT id FROM decisions WHERE status=? AND verification_status<>'REJECTED'
                    AND LOWER(topic)=LOWER(?) AND LOWER(decision_text)=LOWER(?) LIMIT 1""", (dec.status, dec.topic, dec.decision_text)).fetchone()
                if existing:
                    return existing["id"]
            if emb_blob is not None and emb_space_id and space_obj is not None:
                import json as _json

                conn.execute(
                    "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
                    (emb_space_id, _json.dumps(space_obj.as_dict(), sort_keys=True)),
                )
            source_excerpt = _resolve_source_excerpt(conn, dec.source_excerpt, dec.source_message_id)
            conn.execute(
                sql,
                (
                    dec_id, dec.topic, dec.decision_text, dec.status,
                    dec.decided_at, dec.source_message_id, dec.source_conversation_id, dec.author,
                    verification, verified_at, verified_by, emb_blob, emb_space_id, source_excerpt,
                ),
            )
            conn.commit()
            return dec_id

    def get_entities(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            query = "SELECT * FROM entities"
            params: List[Any] = []
            if category:
                query += " WHERE category = ?"
                params.append(category)
            query += " ORDER BY name ASC"
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def get_entity_categories(self) -> List[str]:
        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT DISTINCT category FROM entities WHERE category IS NOT NULL AND TRIM(category) != '' ORDER BY category ASC"
            )
            return [r[0] for r in cur.fetchall()]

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
        with self._get_connection() as conn:
            query = """
                SELECT s.*, e.name AS entity_name, e.category AS entity_category,
                       c.title AS conversation_title, c.provider AS conversation_provider
                FROM statements s
                LEFT JOIN entities e ON s.entity_id = e.id
                LEFT JOIN conversations c ON s.source_conversation_id = c.id
                WHERE 1=1
            """
            params: List[Any] = []
            if trusted_only:
                query += " AND " + trusted_fact_sql()
            if subject is not None:
                query += " AND LOWER(TRIM(s.subject)) = LOWER(TRIM(?))"
                params.append(subject)
            if entity_id:
                query += " AND s.entity_id = ?"
                params.append(entity_id)
            if statement_type:
                query += " AND s.statement_type = ?"
                params.append(statement_type)
            if is_current is not None:
                query += " AND s.is_current = ?"
                params.append(is_current)
            if predicate:
                query += " AND s.predicate = ?"
                params.append(predicate)
            if category:
                query += " AND LOWER(e.category) = LOWER(?)"
                params.append(category)
            elif categories:
                cat_list = [str(c).strip().lower() for c in categories if str(c).strip()]
                if cat_list:
                    placeholders = ",".join("?" for _ in cat_list)
                    query += f" AND LOWER(e.category) IN ({placeholders})"
                    params.extend(cat_list)

            query += " ORDER BY s.valid_from DESC"
            if limit is not None and limit > 0:
                query += " LIMIT ? OFFSET ?"
                params.extend([int(limit), max(0, int(offset))])

            return [_row_dict(r) for r in conn.execute(query, params).fetchall()]

    def get_entities_with_statements(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        entities = self.get_entities(category=category)
        if not entities:
            return []
        ent_ids = [e["id"] for e in entities]
        with self._get_connection() as conn:
            placeholders = ",".join("?" for _ in ent_ids)
            sql = f"""
                SELECT s.*, e.name AS entity_name, e.category AS entity_category,
                       c.title AS conversation_title, c.provider AS conversation_provider
                FROM statements s
                LEFT JOIN entities e ON s.entity_id = e.id
                LEFT JOIN conversations c ON s.source_conversation_id = c.id
                WHERE s.entity_id IN ({placeholders})
                ORDER BY s.valid_from DESC
            """
            stmts_by_ent: Dict[str, List[Dict[str, Any]]] = {}
            for row in conn.execute(sql, ent_ids).fetchall():
                d = _row_dict(row)
                stmts_by_ent.setdefault(d["entity_id"], []).append(d)

            for e in entities:
                e["statements"] = stmts_by_ent.get(e["id"], [])
            return entities

    def get_decisions(
        self,
        status: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
        active_verified_only: bool = False,
    ) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            sql = """
                SELECT d.*, c.title AS conversation_title, c.provider AS conversation_provider
                FROM decisions d
                LEFT JOIN conversations c ON d.source_conversation_id = c.id
                WHERE 1=1
            """
            params: List[Any] = []
            if active_verified_only:
                sql += " AND d.status IN ('ADOPTED', 'EVALUATING') AND d.verification_status IN ('USER_CONFIRMED', 'SOURCE_VERIFIED', 'AUTHORIZED_AGENT')"
            if status:
                sql += " AND d.status = ?"
                params.append(status.upper())
            if query and query.strip():
                clean_q = query.strip()
                sql += " AND (d.topic LIKE ? OR d.decision_text LIKE ?)"
                params.extend([f"%{clean_q}%", f"%{clean_q}%"])
            sql += " ORDER BY d.decided_at DESC"
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params.extend([int(limit), int(offset)])
            return [_row_dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_timeline(
        self,
        subject: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            events: List[Dict[str, Any]] = []
            search_term = (query or subject or "").strip()

            s_query = """
                SELECT s.id, 'statement' as kind, s.statement_type, s.subject, s.predicate, s.object,
                       s.valid_from as event_date, s.is_current, s.author, s.verification_status, c.title as source_title
                FROM statements s
                LEFT JOIN conversations c ON s.source_conversation_id = c.id
            """
            s_params: List[Any] = []
            if search_term:
                s_query += " WHERE (s.subject LIKE ? OR s.predicate LIKE ? OR s.object LIKE ?)"
                pattern = f"%{search_term}%"
                s_params.extend([pattern, pattern, pattern])
            s_query += " ORDER BY s.valid_from ASC"
            events.extend(dict(r) for r in conn.execute(s_query, s_params).fetchall())

            d_query = """
                SELECT d.id, 'decision' as kind, 'DECISION' as statement_type, d.topic as subject,
                       'decided' as predicate, d.decision_text as object,
                       d.decided_at as event_date, 1 as is_current, d.author, d.verification_status, c.title as source_title
                FROM decisions d
                LEFT JOIN conversations c ON d.source_conversation_id = c.id
            """
            d_params: List[Any] = []
            if search_term:
                d_query += " WHERE (d.topic LIKE ? OR d.decision_text LIKE ?)"
                pattern = f"%{search_term}%"
                d_params.extend([pattern, pattern])
            d_query += " ORDER BY d.decided_at ASC"
            events.extend(dict(r) for r in conn.execute(d_query, d_params).fetchall())

            events.sort(key=lambda x: x.get("event_date") or "")
            if limit is not None:
                return events[offset : offset + int(limit)]
            return events

    def update_statement(
        self,
        stmt_id: str,
        statement_type: Optional[str] = None,
        is_current: Optional[int] = None,
        notes: Optional[str] = None,
        conflict_json: Optional[str] = None,
    ) -> bool:
        fields: List[str] = []
        params: List[Any] = []
        if statement_type is not None:
            fields.append("statement_type = ?")
            params.append(statement_type)
        if is_current is not None:
            fields.append("is_current = ?")
            params.append(is_current)
        if notes is not None:
            fields.append("notes = ?")
            params.append(notes)
        if conflict_json is not None:
            fields.append("conflict_json = ?")
            params.append(conflict_json)
        if not fields:
            return False

        emb_blob = None
        emb_space = None
        space_obj = None
        if notes is not None:
            with self._get_connection() as conn:
                existing = conn.execute(
                    "SELECT subject, predicate, object FROM statements WHERE id = ?", (stmt_id,)
                ).fetchone()
            if existing is None:
                return False
            from engramvault.knowledge.embeddings import embed_knowledge_text, statement_embedding_text

            auto_blob, emb_space = embed_knowledge_text(
                statement_embedding_text(existing["subject"], existing["predicate"], existing["object"], notes)
            )
            emb_blob = bytes(auto_blob) if auto_blob is not None else None
            space_obj = getattr(auto_blob, "space", None)
            fields.extend(["embedding = ?", "embedding_space_id = ?"])
            params.extend([emb_blob, emb_space])

        params.append(stmt_id)
        with self._get_connection() as conn:
            if emb_blob is not None and emb_space and space_obj is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
                    (emb_space, json.dumps(space_obj.as_dict(), sort_keys=True)),
                )
            cur = conn.execute(f"UPDATE statements SET {', '.join(fields)} WHERE id = ?", params)
            conn.commit()
            return cur.rowcount > 0

    def delete_statement(self, stmt_id: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM statements WHERE id = ?", (stmt_id,))
            conn.commit()
            return cur.rowcount > 0

    def update_decision(
        self,
        dec_id: str,
        status: Optional[str] = None,
        decision_text: Optional[str] = None,
    ) -> bool:
        fields: List[str] = []
        params: List[Any] = []
        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if decision_text is not None:
            fields.append("decision_text = ?")
            params.append(decision_text)
        if not fields:
            return False

        emb_blob = None
        emb_space = None
        space_obj = None
        if decision_text is not None:
            with self._get_connection() as conn:
                existing = conn.execute("SELECT topic FROM decisions WHERE id = ?", (dec_id,)).fetchone()
            if existing is None:
                return False
            from engramvault.knowledge.embeddings import decision_embedding_text, embed_knowledge_text

            auto_blob, emb_space = embed_knowledge_text(
                decision_embedding_text(existing["topic"], decision_text)
            )
            emb_blob = bytes(auto_blob) if auto_blob is not None else None
            space_obj = getattr(auto_blob, "space", None)
            fields.extend(["embedding = ?", "embedding_space_id = ?"])
            params.extend([emb_blob, emb_space])

        params.append(dec_id)
        with self._get_connection() as conn:
            if emb_blob is not None and emb_space and space_obj is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
                    (emb_space, json.dumps(space_obj.as_dict(), sort_keys=True)),
                )
            cur = conn.execute(f"UPDATE decisions SET {', '.join(fields)} WHERE id = ?", params)
            conn.commit()
            return cur.rowcount > 0

    def delete_decision(self, dec_id: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM decisions WHERE id = ?", (dec_id,))
            conn.commit()
            return cur.rowcount > 0

    def update_entity(
        self,
        entity_id: str,
        name: Optional[str] = None,
        category: Optional[str] = None,
    ) -> bool:
        clean_name: Optional[str] = None
        if name is not None:
            clean_name = name.strip()
            if not clean_name:
                raise ValueError("Entity name cannot be empty")
        clean_cat: Optional[str] = None
        if category is not None:
            clean_cat = (
                re.sub(r"[^a-z0-9_]+", "_", category.strip().lower()).strip("_") or "general"
            )
            clean_cat = _CANONICAL_CATEGORY_MAP.get(clean_cat, clean_cat)
        if clean_name is None and clean_cat is None:
            return False

        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id, name, normalized_name, category FROM entities WHERE id = ?",
                (entity_id,),
            ).fetchone()
            if existing is None:
                conn.commit()
                return False

            fields, params = [], []
            if clean_name is not None:
                norm_name = clean_name.lower()
                collision = conn.execute(
                    "SELECT id FROM entities WHERE normalized_name = ? AND id <> ? LIMIT 1",
                    (norm_name, entity_id),
                ).fetchone()
                if collision is not None:
                    conn.commit()
                    raise FileExistsError(f"Entity '{clean_name}' already exists")
                fields.extend(["name = ?", "normalized_name = ?"])
                params.extend([clean_name, norm_name])
            if clean_cat is not None:
                fields.append("category = ?")
                params.append(clean_cat)

            params.append(entity_id)
            conn.execute(f"UPDATE entities SET {', '.join(fields)} WHERE id = ?", params)

            # Propagate renames to statements (subject/object), triggering FTS5 updates and clearing stale embeddings (#81)
            if clean_name is not None and clean_name != existing["name"]:
                conn.execute(
                    "UPDATE statements SET subject = ?, embedding = NULL, embedding_space_id = NULL WHERE entity_id = ?",
                    (clean_name, entity_id),
                )
                conn.execute(
                    "UPDATE statements SET object = ?, embedding = NULL, embedding_space_id = NULL WHERE object_entity_id = ?",
                    (clean_name, entity_id),
                )
            conn.commit()
            return True

    def delete_entity(self, entity_id: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM entities WHERE id = ?", (entity_id,))
            conn.commit()
            return cur.rowcount > 0

    def reset_knowledge_layer(self, wipe_all: bool = False) -> Dict[str, int]:
        """
        Resets conversation-derived knowledge for batch re-enrichment (#81).
        By default (`wipe_all=False`), preserves USER_CONFIRMED and manual (`source_conversation_id IS NULL`)
        records and their referenced entities. Pass `wipe_all=True` for a complete wipe.
        """
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if wipe_all:
                s_del = conn.execute("DELETE FROM statements").rowcount
                d_del = conn.execute("DELETE FROM decisions").rowcount
                e_del = conn.execute("DELETE FROM entities").rowcount
            else:
                s_del = conn.execute(
                    """
                    DELETE FROM statements
                    WHERE source_conversation_id IS NOT NULL
                      AND verification_status <> 'USER_CONFIRMED'
                    """
                ).rowcount
                d_del = conn.execute(
                    """
                    DELETE FROM decisions
                    WHERE source_conversation_id IS NOT NULL
                      AND verification_status <> 'USER_CONFIRMED'
                    """
                ).rowcount
                e_del = conn.execute(
                    """
                    DELETE FROM entities
                    WHERE id NOT IN (SELECT DISTINCT entity_id FROM statements WHERE entity_id IS NOT NULL)
                      AND id NOT IN (SELECT DISTINCT object_entity_id FROM statements WHERE object_entity_id IS NOT NULL)
                    """
                ).rowcount
            conn.execute(
                """
                UPDATE conversations
                SET metadata_json = json_remove(
                    metadata_json,
                    '$.enriched',
                    '$.enriched_at',
                    '$.extractor_model',
                    '$.extracted_count',
                    '$.enriched_message_count'
                )
                WHERE metadata_json IS NOT NULL
                  AND json_valid(metadata_json) = 1
                  AND (
                      json_extract(metadata_json, '$.enriched') IS NOT NULL
                      OR json_extract(metadata_json, '$.enriched_message_count') IS NOT NULL
                  )
                """
            )
            conn.commit()
            return {
                "statements_deleted": max(0, s_del),
                "decisions_deleted": max(0, d_del),
                "entities_deleted": max(0, e_del),
                "wipe_all": int(bool(wipe_all)),
            }

    def get_conversation_knowledge(self, conv_id: str) -> Dict[str, Any]:
        with self._get_connection() as conn:
            s_cur = conn.execute(
                """
                SELECT s.*, e.name AS entity_name, e.category AS entity_category
                FROM statements s
                LEFT JOIN entities e ON s.entity_id = e.id
                WHERE s.source_conversation_id = ?
                ORDER BY s.statement_type ASC, s.valid_from DESC
                """,
                (conv_id,),
            )
            d_cur = conn.execute(
                "SELECT * FROM decisions WHERE source_conversation_id = ? ORDER BY decided_at DESC",
                (conv_id,),
            )
            return {
                "statements": [_row_dict(r) for r in s_cur.fetchall()],
                "decisions": [_row_dict(r) for r in d_cur.fetchall()],
            }

    def cleanup_heuristic_noise(self) -> Dict[str, int]:
        """
        Purges legacy false-positive regex statements, self-ingested test decisions,
        and any resulting orphan entities (Issue #13).
        """
        from engramvault.knowledge.extractor import is_valid_decision_candidate, is_valid_entity_candidate

        stmts_removed = 0
        decs_removed = 0
        orphans_removed = 0

        with self._get_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")

            # 1. Remove heuristic statements whose subject fails entity candidate validation
            heur_stmts = conn.execute(
                "SELECT id, subject FROM statements WHERE notes IN ('Dichiarato dall''utente', 'Oggetto venduto/dismesso', 'Scelto come principale')"
            ).fetchall()
            bad_stmt_ids = [r["id"] for r in heur_stmts if not is_valid_entity_candidate(r["subject"] or "")]
            for sid in bad_stmt_ids:
                cur = conn.execute("DELETE FROM statements WHERE id = ?", (sid,))
                stmts_removed += max(0, cur.rowcount)

            # 2. Remove invalid/self-ingested heuristic decisions and exact duplicate personal decisions
            heur_decs = conn.execute(
                "SELECT id, topic, decision_text FROM decisions ORDER BY decided_at DESC, rowid DESC"
            ).fetchall()
            seen_dec_keys = set()
            bad_dec_ids = []
            for r in heur_decs:
                d_id = r["id"]
                topic = (r["topic"] or "").strip()
                d_text = (r["decision_text"] or "").strip()
                if topic == "Decisione Personale" and not is_valid_decision_candidate(d_text):
                    bad_dec_ids.append(d_id)
                    continue
                key = (topic.lower(), d_text.lower())
                if topic == "Decisione Personale" and key in seen_dec_keys:
                    bad_dec_ids.append(d_id)
                else:
                    seen_dec_keys.add(key)

            for did in bad_dec_ids:
                cur = conn.execute("DELETE FROM decisions WHERE id = ?", (did,))
                decs_removed += max(0, cur.rowcount)

            # 3. Clean up orphan entities that have no statements (subject or object)
            del_ent = conn.execute(
                """
                DELETE FROM entities
                WHERE id NOT IN (SELECT DISTINCT entity_id FROM statements WHERE entity_id IS NOT NULL)
                  AND id NOT IN (SELECT DISTINCT object_entity_id FROM statements WHERE object_entity_id IS NOT NULL)
                """
            )
            orphans_removed = max(0, del_ent.rowcount)
            conn.commit()

        return {
            "statements_removed": stmts_removed,
            "decisions_removed": decs_removed,
            "orphan_entities_removed": orphans_removed,
        }
