"""Knowledge Graph relations and BFS traversal repository backed by unified statements (#36)."""

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from engramvault.db.models import RelationRecord
from engramvault.verification import TRUSTED_STATES


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class GraphRepository:
    """Manages typed entity relations stored as statements with object_entity_id and multi-hop BFS traversal."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def insert_relation(
        self,
        rel: RelationRecord,
        verification_status: Optional[str] = None,
        author: str = "user",
        notes: Optional[str] = None,
    ) -> str:
        rel_id = rel.id or str(uuid.uuid4())
        clean_type = (
            re.sub(r"[^a-z0-9_]+", "_", (rel.relation_type or "relates_to").strip().lower()).strip("_")
            or "relates_to"
        )
        now_iso = _utc_now_iso()
        # Resolve entity names and compute embedding outside SQLite BEGIN IMMEDIATE write lock (#71)
        with self._get_connection() as conn:
            from_row = conn.execute("SELECT name FROM entities WHERE id = ?", (rel.from_entity_id,)).fetchone()
            to_row = conn.execute("SELECT name FROM entities WHERE id = ?", (rel.to_entity_id,)).fetchone()
        if not from_row or not to_row:
            raise LookupError("Source or target entity not found for relation")

        from engramvault.knowledge.embeddings import embed_knowledge_text, statement_embedding_text

        auto_blob, auto_space = embed_knowledge_text(
            statement_embedding_text(from_row["name"], clean_type, to_row["name"], notes)
        )
        emb_blob = bytes(auto_blob) if auto_blob is not None else None
        space_obj = getattr(auto_blob, "space", None)

        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """
                SELECT id FROM statements
                WHERE entity_id = ? AND object_entity_id = ? AND LOWER(predicate) = LOWER(?)
                  AND is_current = 1 AND verification_status <> 'REJECTED'
                LIMIT 1
                """,
                (rel.from_entity_id, rel.to_entity_id, clean_type),
            ).fetchone()
            if existing:
                conn.commit()
                return existing["id"]

            src_conv_id = None
            if rel.source_message_id:
                msg_row = conn.execute(
                    "SELECT conversation_id FROM messages WHERE id = ?", (rel.source_message_id,)
                ).fetchone()
                if msg_row:
                    src_conv_id = msg_row["conversation_id"]

            state = verification_status
            if state is None:
                state = "USER_CONFIRMED" if (author == "user" and not rel.source_message_id) else "PENDING"
            verified_at = now_iso if state in TRUSTED_STATES else None
            verified_by = author if verified_at else None

            if emb_blob is not None and auto_space and space_obj is not None:
                import json as _json

                conn.execute(
                    "INSERT OR IGNORE INTO embedding_spaces(id, descriptor) VALUES (?, ?)",
                    (auto_space, _json.dumps(space_obj.as_dict(), sort_keys=True)),
                )

            conn.execute(
                """
                INSERT INTO statements (
                    id, entity_id, object_entity_id, statement_type, subject, predicate, object,
                    author, confidence, source_message_id, source_conversation_id,
                    valid_from, valid_until, is_current, supersedes_id, notes, conflict_json,
                    verification_status, verified_at, verified_by, embedding, embedding_space_id
                ) VALUES (?, ?, ?, 'FACT', ?, ?, ?, ?, 1.0, ?, ?, ?, NULL, 1, NULL, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    rel_id,
                    rel.from_entity_id,
                    rel.to_entity_id,
                    from_row["name"],
                    clean_type,
                    to_row["name"],
                    author,
                    rel.source_message_id,
                    src_conv_id,
                    now_iso,
                    notes or "Knowledge Graph relation",
                    state,
                    verified_at,
                    verified_by,
                    emb_blob,
                    auto_space,
                ),
            )
            conn.commit()
            return rel_id

    def delete_relation(self, rel_id: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute(
                "DELETE FROM statements WHERE id = ? AND object_entity_id IS NOT NULL", (rel_id,)
            )
            conn.commit()
            return cur.rowcount > 0

    def get_relations(
        self,
        entity_id: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            where_clauses = ["s.object_entity_id IS NOT NULL", "s.verification_status <> 'REJECTED'"]
            params: List[Any] = []
            if not include_historical:
                where_clauses.append("s.is_current = 1")
            if trusted_only:
                where_clauses.append(
                    "s.verification_status IN ('USER_CONFIRMED', 'SOURCE_VERIFIED', 'AUTHORIZED_AGENT')"
                )
            if entity_id:
                where_clauses.append("(s.entity_id = ? OR s.object_entity_id = ?)")
                params.extend([entity_id, entity_id])
            if relation_type:
                where_clauses.append("LOWER(s.predicate) = LOWER(?)")
                params.append(relation_type.strip())

            sql = f"""
                SELECT s.id, s.predicate AS relation_type, s.source_message_id,
                       s.entity_id AS from_entity_id, e1.name AS from_name, e1.category AS from_category,
                       s.object_entity_id AS to_entity_id, e2.name AS to_name, e2.category AS to_category,
                       s.is_current, s.valid_from, s.valid_until, s.verification_status
                FROM statements s
                JOIN entities e1 ON s.entity_id = e1.id
                JOIN entities e2 ON s.object_entity_id = e2.id
                WHERE {" AND ".join(where_clauses)}
                ORDER BY s.rowid DESC
                LIMIT ? OFFSET ?
            """
            params.extend([limit, offset])
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def find_related_entities(
        self,
        entity_ids: List[str],
        limit: int = 50,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> List[Dict[str, Any]]:
        if not entity_ids:
            return []
        placeholders = ",".join("?" for _ in entity_ids)
        extra_filters = ["s.object_entity_id IS NOT NULL", "s.verification_status <> 'REJECTED'"]
        if not include_historical:
            extra_filters.append("s.is_current = 1")
        if trusted_only:
            extra_filters.append(
                "s.verification_status IN ('USER_CONFIRMED', 'SOURCE_VERIFIED', 'AUTHORIZED_AGENT')"
            )
        sql = f"""
            SELECT s.id, s.predicate AS relation_type, s.source_message_id,
                   COALESCE(s.source_conversation_id, m.conversation_id) AS source_conversation_id,
                   s.entity_id AS from_entity_id, e1.name AS from_name, e1.category AS from_category,
                   s.object_entity_id AS to_entity_id, e2.name AS to_name, e2.category AS to_category,
                   s.is_current, s.valid_from, s.valid_until, s.verification_status
            FROM statements s
            JOIN entities e1 ON s.entity_id = e1.id
            JOIN entities e2 ON s.object_entity_id = e2.id
            LEFT JOIN messages m ON m.id = s.source_message_id
            WHERE {" AND ".join(extra_filters)}
              AND (s.entity_id IN ({placeholders}) OR s.object_entity_id IN ({placeholders}))
            ORDER BY s.rowid DESC
            LIMIT ?
        """
        params = list(entity_ids) + list(entity_ids) + [limit]
        with self._get_connection() as conn:
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def get_entity_graph(
        self,
        entity_name_or_id: str,
        depth: int = 1,
        include_historical: bool = False,
        trusted_only: bool = False,
    ) -> Dict[str, Any]:
        """Performs BFS graph traversal around an entity over unified statements up to depth 1..3."""
        target = entity_name_or_id.strip()
        norm_target = target.lower()

        with self._get_connection() as conn:
            cur = conn.execute(
                "SELECT id, name, category, normalized_name FROM entities WHERE id = ? OR normalized_name = ?",
                (target, norm_target),
            )
            root = cur.fetchone()
            if not root:
                cur = conn.execute(
                    "SELECT id, name, category, normalized_name FROM entities WHERE name LIKE ? LIMIT 1",
                    (f"%{target}%",),
                )
                root = cur.fetchone()

            if not root:
                return {"root": None, "depth": depth, "nodes": [], "edges": [], "statements": []}

            root_dict = dict(root)
            visited_node_ids = {root_dict["id"]}
            current_frontier = {root_dict["id"]}
            collected_edges: Dict[str, Dict[str, Any]] = {}

            edge_filters = ["s.object_entity_id IS NOT NULL", "s.verification_status <> 'REJECTED'"]
            if not include_historical:
                edge_filters.append("s.is_current = 1")
            if trusted_only:
                edge_filters.append(
                    "s.verification_status IN ('USER_CONFIRMED', 'SOURCE_VERIFIED', 'AUTHORIZED_AGENT')"
                )
            edge_where = " AND ".join(edge_filters)

            max_depth = max(1, min(depth, 3))
            for _ in range(max_depth):
                if not current_frontier:
                    break
                frontier_placeholders = ",".join("?" for _ in current_frontier)
                rel_sql = f"""
                    SELECT s.id, s.predicate AS relation_type,
                           s.entity_id AS from_entity_id, e1.name AS from_name, e1.category AS from_category,
                           s.object_entity_id AS to_entity_id, e2.name AS to_name, e2.category AS to_category,
                           s.is_current, s.valid_from, s.valid_until, s.verification_status
                    FROM statements s
                    JOIN entities e1 ON s.entity_id = e1.id
                    JOIN entities e2 ON s.object_entity_id = e2.id
                    WHERE {edge_where}
                      AND (s.entity_id IN ({frontier_placeholders}) OR s.object_entity_id IN ({frontier_placeholders}))
                """
                params = list(current_frontier) + list(current_frontier)
                cur_rels = conn.execute(rel_sql, params).fetchall()

                next_frontier = set()
                for r in cur_rels:
                    collected_edges[r["id"]] = dict(r)
                    for nid in (r["from_entity_id"], r["to_entity_id"]):
                        if nid not in visited_node_ids:
                            visited_node_ids.add(nid)
                            next_frontier.add(nid)
                current_frontier = next_frontier

            node_placeholders = ",".join("?" for _ in visited_node_ids)
            nodes_cur = conn.execute(
                f"SELECT id, name, category, normalized_name FROM entities WHERE id IN ({node_placeholders}) ORDER BY name ASC",
                list(visited_node_ids),
            )
            nodes = [dict(r) for r in nodes_cur.fetchall()]

            stmt_current = "" if include_historical else " AND s.is_current = 1"
            stmts_cur = conn.execute(
                f"""
                SELECT s.id, s.entity_id, s.object_entity_id, s.statement_type, s.subject, s.predicate,
                       s.object, s.notes, s.verification_status, s.is_current,
                       e.name AS entity_name, e.category AS entity_category
                FROM statements s
                JOIN entities e ON s.entity_id = e.id
                WHERE s.entity_id IN ({node_placeholders}){stmt_current} AND s.verification_status <> 'REJECTED'
                ORDER BY s.valid_from DESC
                LIMIT 50
                """,
                list(visited_node_ids),
            )
            stmts = [dict(s) for s in stmts_cur.fetchall()]

            return {
                "root": root_dict,
                "depth": depth,
                "nodes": nodes,
                "edges": list(collected_edges.values()),
                "statements": stmts,
            }

    def merge_entities(self, source_id: str, target_id: str) -> Dict[str, Any]:
        """
        Atomically merges `source_id` into `target_id` (Issues #17 & #36):
        - Reassigns both `entity_id` and `object_entity_id` on statements
        - Removes self-loop edges (`entity_id == object_entity_id`)
        - Deduplicates duplicate active graph edges
        - Deletes `source_id` entity record
        """
        s_id = (source_id or "").strip()
        t_id = (target_id or "").strip()
        if not s_id or not t_id:
            raise ValueError("source_id e target_id sono obbligatori")
        if s_id == t_id:
            raise ValueError("source_id e target_id devono essere distinti")

        with self._get_connection() as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            src = conn.execute("SELECT id, name, category, normalized_name FROM entities WHERE id = ?", (s_id,)).fetchone()
            tgt = conn.execute("SELECT id, name, category, normalized_name FROM entities WHERE id = ?", (t_id,)).fetchone()
            if not src:
                raise LookupError(f"Entità sorgente non trovata: {s_id}")
            if not tgt:
                raise LookupError(f"Entità destinazione non trovata: {t_id}")

            src_name = src["name"]
            tgt_name = tgt["name"]

            if (tgt["category"] or "general") == "general" and (src["category"] or "general") != "general":
                conn.execute("UPDATE entities SET category = ? WHERE id = ?", (src["category"], t_id))

            # Remove direct edges between source and target (would become self-loops)
            loop_cur = conn.execute(
                """
                DELETE FROM statements
                WHERE object_entity_id IS NOT NULL
                  AND ((entity_id = ? AND object_entity_id = ?) OR (entity_id = ? AND object_entity_id = ?))
                """,
                (s_id, t_id, t_id, s_id),
            )
            loops_removed = max(0, loop_cur.rowcount)

            # Reassign outgoing scalar statements vs outgoing graph edges separately for accurate counts
            conn.execute(
                "UPDATE statements SET subject = ?, embedding = NULL, embedding_space_id = NULL WHERE entity_id = ? AND LOWER(subject) = LOWER(?)",
                (tgt_name, s_id, src_name),
            )
            scalar_cur = conn.execute(
                "UPDATE statements SET entity_id = ? WHERE entity_id = ? AND object_entity_id IS NULL",
                (t_id, s_id),
            )
            stmts_moved = max(0, scalar_cur.rowcount)

            out_edge_cur = conn.execute(
                "UPDATE statements SET entity_id = ? WHERE entity_id = ? AND object_entity_id IS NOT NULL",
                (t_id, s_id),
            )

            # Reassign incoming graph edges (object_entity_id)
            conn.execute(
                "UPDATE statements SET object = ?, embedding = NULL, embedding_space_id = NULL WHERE object_entity_id = ? AND LOWER(object) = LOWER(?)",
                (tgt_name, s_id, src_name),
            )
            in_cur = conn.execute(
                "UPDATE statements SET object_entity_id = ? WHERE object_entity_id = ?",
                (t_id, s_id),
            )
            rels_moved = max(0, out_edge_cur.rowcount) + max(0, in_cur.rowcount)

            # Deduplicate identical active edges touching the merged target entity only,
            # preserving trusted verification states over PENDING/DISPUTED/REJECTED (#74).
            status_rank = {
                "USER_CONFIRMED": 0,
                "SOURCE_VERIFIED": 1,
                "AUTHORIZED_AGENT": 2,
                "DISPUTED": 3,
                "PENDING": 4,
                "REJECTED": 5,
            }
            edge_rows = conn.execute(
                """
                SELECT id, entity_id, object_entity_id, predicate, verification_status, valid_from
                FROM statements
                WHERE object_entity_id IS NOT NULL AND is_current = 1
                  AND (entity_id = ? OR object_entity_id = ?)
                """,
                (t_id, t_id),
            ).fetchall()
            grouped_edges: Dict[tuple, List[sqlite3.Row]] = {}
            for row in edge_rows:
                key = (row["entity_id"], row["object_entity_id"], (row["predicate"] or "").lower())
                grouped_edges.setdefault(key, []).append(row)
            dup_ids: List[str] = []
            for group in grouped_edges.values():
                if len(group) <= 1:
                    continue
                group.sort(key=lambda r: r["id"])
                group.sort(key=lambda r: r["valid_from"] or "", reverse=True)
                group.sort(key=lambda r: status_rank.get(r["verification_status"] or "PENDING", 4))
                dup_ids.extend(r["id"] for r in group[1:])
            if dup_ids:
                conn.executemany("DELETE FROM statements WHERE id = ?", [(did,) for did in dup_ids])

            conn.execute("DELETE FROM entities WHERE id = ?", (s_id,))
            conn.commit()

            return {
                "status": "success",
                "target_id": t_id,
                "target_name": tgt_name,
                "merged_source_id": s_id,
                "merged_source_name": src_name,
                "statements_reassigned": stmts_moved,
                "relations_reassigned": rels_moved,
                "self_loops_removed": loops_removed,
            }

    def find_duplicate_entities(self, category: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Identifies candidate synonym/duplicate entity pairs (e.g. 'proxmox' vs 'proxmox ve', 'pi-hole' vs 'pihole')."""
        with self._get_connection() as conn:
            sql = "SELECT id, name, category, normalized_name FROM entities"
            params: List[Any] = []
            if category:
                sql += " WHERE LOWER(category) = LOWER(?)"
                params.append(category)
            sql += " ORDER BY LENGTH(normalized_name) ASC, name ASC LIMIT 800"
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        candidates: List[Dict[str, Any]] = []
        n = len(rows)
        for i in range(n):
            if len(candidates) >= limit:
                break
            e_short = rows[i]
            norm_s = e_short["normalized_name"]
            if len(norm_s) < 3:
                continue
            alnum_s = re.sub(r"[^a-z0-9]+", "", norm_s)

            for j in range(i + 1, n):
                e_long = rows[j]
                norm_l = e_long["normalized_name"]
                alnum_l = re.sub(r"[^a-z0-9]+", "", norm_l)

                reason = None
                if alnum_s and alnum_s == alnum_l:
                    reason = "punctuation_variant"
                elif norm_l.startswith(norm_s + " ") or norm_l.endswith(" " + norm_s):
                    reason = "prefix_or_suffix_alias"

                if reason:
                    candidates.append(
                        {
                            "source": e_short,
                            "target": e_long,
                            "reason": reason,
                        }
                    )
                    if len(candidates) >= limit:
                        break

        return candidates
