"""Knowledge Graph relations and BFS traversal repository."""

import re
import sqlite3
import uuid
from typing import Any, Callable, Dict, List, Optional

from engramvault.db.models import RelationRecord


class GraphRepository:
    """Manages typed entity relations and multi-hop BFS graph traversal."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def insert_relation(self, rel: RelationRecord) -> str:
        rel_id = rel.id or str(uuid.uuid4())
        clean_type = (
            re.sub(r"[^a-z0-9_]+", "_", (rel.relation_type or "relates_to").strip().lower()).strip("_")
            or "relates_to"
        )
        sql = (
            "INSERT OR IGNORE INTO relations (id, from_entity_id, to_entity_id, relation_type, source_message_id) "
            "VALUES (?, ?, ?, ?, ?)"
        )
        with self._get_connection() as conn:
            conn.execute(sql, (rel_id, rel.from_entity_id, rel.to_entity_id, clean_type, rel.source_message_id))
            conn.commit()
            cur = conn.execute(
                "SELECT id FROM relations WHERE from_entity_id = ? AND to_entity_id = ? AND relation_type = ?",
                (rel.from_entity_id, rel.to_entity_id, clean_type),
            )
            row = cur.fetchone()
            return row["id"] if row else rel_id

    def delete_relation(self, rel_id: str) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM relations WHERE id = ?", (rel_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_relations(
        self,
        entity_id: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            where_clauses = ["1=1"]
            params: List[Any] = []
            if entity_id:
                where_clauses.append("(r.from_entity_id = ? OR r.to_entity_id = ?)")
                params.extend([entity_id, entity_id])
            if relation_type:
                where_clauses.append("r.relation_type = ?")
                params.append(relation_type.strip().lower())

            sql = f"""
                SELECT r.id, r.relation_type, r.source_message_id,
                       r.from_entity_id, e1.name AS from_name, e1.category AS from_category,
                       r.to_entity_id, e2.name AS to_name, e2.category AS to_category
                FROM relations r
                JOIN entities e1 ON r.from_entity_id = e1.id
                JOIN entities e2 ON r.to_entity_id = e2.id
                WHERE {" AND ".join(where_clauses)}
                ORDER BY r.rowid DESC
                LIMIT ? OFFSET ?
            """
            params.extend([limit, offset])
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def find_related_entities(self, entity_ids: List[str], limit: int = 50) -> List[Dict[str, Any]]:
        if not entity_ids:
            return []
        placeholders = ",".join("?" for _ in entity_ids)
        sql = f"""
            SELECT r.id, r.relation_type, r.source_message_id, m.conversation_id AS source_conversation_id,
                   r.from_entity_id, e1.name AS from_name, e1.category AS from_category,
                   r.to_entity_id, e2.name AS to_name, e2.category AS to_category
            FROM relations r
            JOIN entities e1 ON r.from_entity_id = e1.id
            JOIN entities e2 ON r.to_entity_id = e2.id
            LEFT JOIN messages m ON m.id = r.source_message_id
            WHERE r.from_entity_id IN ({placeholders}) OR r.to_entity_id IN ({placeholders})
            ORDER BY r.rowid DESC
            LIMIT ?
        """
        params = list(entity_ids) + list(entity_ids) + [limit]
        with self._get_connection() as conn:
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def get_entity_graph(self, entity_name_or_id: str, depth: int = 1) -> Dict[str, Any]:
        """Performs BFS graph traversal around an entity up to specified depth (1 to 3)."""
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

            max_depth = max(1, min(depth, 3))
            for _ in range(max_depth):
                if not current_frontier:
                    break
                frontier_placeholders = ",".join("?" for _ in current_frontier)
                rel_sql = f"""
                    SELECT r.id, r.relation_type,
                           r.from_entity_id, e1.name AS from_name, e1.category AS from_category,
                           r.to_entity_id, e2.name AS to_name, e2.category AS to_category
                    FROM relations r
                    JOIN entities e1 ON r.from_entity_id = e1.id
                    JOIN entities e2 ON r.to_entity_id = e2.id
                    WHERE r.from_entity_id IN ({frontier_placeholders}) OR r.to_entity_id IN ({frontier_placeholders})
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

            stmts_cur = conn.execute(
                f"""
                SELECT s.id, s.entity_id, s.statement_type, s.subject, s.predicate, s.object, s.notes, s.verification_status, s.is_current,
                       e.name AS entity_name, e.category AS entity_category
                FROM statements s
                JOIN entities e ON s.entity_id = e.id
                WHERE s.entity_id IN ({node_placeholders}) AND s.is_current = 1 AND s.verification_status <> 'REJECTED'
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
        Atomically merges `source_id` into `target_id` (Issue #17):
        - Reassigns statements from source to target (updating `subject` when matching source name)
        - Reassigns incoming/outgoing relations without violating UNIQUE(from_entity_id, to_entity_id, relation_type)
        - Removes self-loops (`from_entity_id == to_entity_id`)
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

            # 1. Promote target category if target is 'general' and source has a specific category
            if (tgt["category"] or "general") == "general" and (src["category"] or "general") != "general":
                conn.execute("UPDATE entities SET category = ? WHERE id = ?", (src["category"], t_id))

            # 2. Reassign statements and canonicalize subject name
            conn.execute(
                "UPDATE statements SET subject = ? WHERE entity_id = ? AND LOWER(subject) = LOWER(?)",
                (tgt_name, s_id, src_name),
            )
            s_cur = conn.execute("UPDATE statements SET entity_id = ? WHERE entity_id = ?", (t_id, s_id))
            stmts_moved = max(0, s_cur.rowcount)

            # 3. Remove relations directly between source and target (would become self-loops)
            loop_cur = conn.execute(
                "DELETE FROM relations WHERE (from_entity_id = ? AND to_entity_id = ?) OR (from_entity_id = ? AND to_entity_id = ?)",
                (s_id, t_id, t_id, s_id),
            )
            loops_removed = max(0, loop_cur.rowcount)

            # 4. Reassign outgoing and incoming relations safely (OR IGNORE + cleanup duplicates)
            out_cur = conn.execute(
                "UPDATE OR IGNORE relations SET from_entity_id = ? WHERE from_entity_id = ?",
                (t_id, s_id),
            )
            conn.execute("DELETE FROM relations WHERE from_entity_id = ?", (s_id,))

            in_cur = conn.execute(
                "UPDATE OR IGNORE relations SET to_entity_id = ? WHERE to_entity_id = ?",
                (t_id, s_id),
            )
            conn.execute("DELETE FROM relations WHERE to_entity_id = ?", (s_id,))
            rels_moved = max(0, out_cur.rowcount) + max(0, in_cur.rowcount)

            # 5. Delete source entity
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
