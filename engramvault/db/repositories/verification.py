"""Atomic verification transitions and pending review queries."""

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable

from engramvault.verification import trusted_fact_sql


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class VerificationRepository:
    def __init__(
        self,
        get_connection: Callable[[], sqlite3.Connection],
        on_mutate: Callable[[], Any] | None = None,
    ):
        self._get_connection = get_connection
        self._on_mutate = on_mutate

    def _notify_mutated(self) -> None:
        if self._on_mutate is not None:
            self._on_mutate()

    def review(
        self,
        kind: str,
        record_id: str,
        action: str,
        reviewer: str = "user",
        value: str | None = None,
        allow_supersede: bool = True,
    ) -> dict:
        if kind not in ("statement", "decision") or action not in (
            "confirm",
            "reject",
            "edit",
            "archive",
        ):
            raise ValueError("Invalid review action")
        table = "statements" if kind == "statement" else "decisions"
        result: dict | None = None
        mutated = False
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            record = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
            if record is None:
                raise LookupError("Record not found")
            record = dict(record)
            record.pop("embedding", None)
            timestamp = now_iso()
            if action == "archive":
                if kind != "statement":
                    raise ValueError("Only statements can be archived")
                conn.execute(
                    "UPDATE statements SET is_current=0, valid_until=COALESCE(valid_until, ?) WHERE id=?",
                    (timestamp, record_id),
                )
                self._audit(
                    conn, kind, record, action, reviewer, timestamp, record["verification_status"]
                )
                mutated = True
                result = {"id": record_id, "archived": True}
            elif action == "edit":
                if record["verification_status"] in (
                    "USER_CONFIRMED",
                    "SOURCE_VERIFIED",
                    "AUTHORIZED_AGENT",
                ):
                    raise ValueError(
                        "Only pending or disputed knowledge can be edited in the review queue"
                    )
                if not value or not value.strip():
                    raise ValueError("Edited value is required")
                state = "PENDING"
                if kind == "statement":
                    from engramvault.knowledge.contradiction import detect_contradiction_in_transaction

                    conflict = detect_contradiction_in_transaction(
                        conn, record["subject"], record["predicate"], value.strip()
                    )
                    conflict_json = json.dumps(conflict) if conflict["has_conflict"] else None
                    state = "DISPUTED" if conflict_json else "PENDING"
                    conn.execute(
                        "UPDATE statements SET object=?, verification_status=?, verified_at=NULL, verified_by=NULL, conflict_json=?, embedding=NULL, embedding_space_id=NULL WHERE id=?",
                        (value.strip(), state, conflict_json, record_id),
                    )
                else:
                    conn.execute(
                        "UPDATE decisions SET decision_text=?, verification_status='PENDING', verified_at=NULL, verified_by=NULL, embedding=NULL, embedding_space_id=NULL WHERE id=?",
                        (value.strip(), record_id),
                    )
                self._audit(conn, kind, record, "edit", reviewer, timestamp, state)
                mutated = True
                result = {"id": record_id, "verification_status": state}
            else:
                status = "REJECTED"
                if action == "confirm":
                    status = "AUTHORIZED_AGENT" if reviewer == "authorized_agent" else "USER_CONFIRMED"
                if record["verification_status"] == status and (
                    kind != "statement"
                    or (
                        record["is_current"] == 1
                        and record["statement_type"] == "FACT"
                        and not record.get("conflict_json")
                    )
                    or action == "reject"
                ):
                    result = {"id": record_id, "verification_status": status}
                else:
                    supersedes = None
                    if kind == "statement" and action == "confirm":
                        supersedes = self._supersede(conn, record, timestamp, allow_supersede)
                        conn.execute(
                            "UPDATE statements SET statement_type='FACT', is_current=1, valid_from=COALESCE(valid_from, ?), valid_until=NULL, supersedes_id=COALESCE(?, supersedes_id), conflict_json=NULL WHERE id=?",
                            (timestamp, supersedes, record_id),
                        )
                    conn.execute(
                        f"UPDATE {table} SET verification_status=?, verified_at=?, verified_by=? WHERE id=?",
                        (status, timestamp, reviewer, record_id),
                    )
                    self._audit(conn, kind, record, action, reviewer, timestamp, status)
                    mutated = True
                    result = {"id": record_id, "verification_status": status, "supersedes_id": supersedes}
        if mutated:
            self._notify_mutated()
        return result or {"id": record_id}

    @staticmethod
    def _audit(
        conn: sqlite3.Connection,
        kind: str,
        record: dict,
        action: str,
        reviewer: str,
        timestamp: str,
        status: str,
    ) -> None:
        conn.execute(
            """INSERT INTO verification_events(record_kind,record_id,action,reviewer,reviewed_at,previous_status,resulting_status)
            VALUES(?,?,?,?,?,?,?)""",
            (kind, record["id"], action, reviewer, timestamp, record["verification_status"], status),
        )

    @staticmethod
    def _supersede(
        conn: sqlite3.Connection, record: dict, timestamp: str, allow_supersede: bool
    ) -> str | None:
        from engramvault.knowledge.predicates import (
            normalize_predicate,
            normalized_value,
            predicate_policy,
        )

        predicate = normalize_predicate(record["predicate"])
        policy = predicate_policy(predicate)
        if policy == "multiple":
            return None
        rows = conn.execute(
            "SELECT s.* FROM statements s WHERE "
            + trusted_fact_sql()
            + " AND LOWER(s.subject)=LOWER(?) AND s.id<>? ORDER BY s.valid_from DESC, s.id",
            (record["subject"], record["id"]),
        ).fetchall()
        conflicting = [
            row
            for row in rows
            if normalize_predicate(row["predicate"]) == predicate
            and normalized_value(row["object"], predicate)
            != normalized_value(record["object"], predicate)
        ]
        if not conflicting:
            return None
        if policy == "unknown":
            raise ValueError(
                "Predicate cardinality is unknown; review or archive the conflicting value first"
            )
        if not allow_supersede:
            raise ValueError("Conflicting facts require human review")
        if record.get("verification_status") == "SOURCE_VERIFIED":
            later = [row for row in conflicting if (row["valid_from"] or "") > timestamp]
            if later:
                earliest = min(row["valid_from"] for row in later)
                conn.execute(
                    "UPDATE statements SET is_current=0, valid_until=? WHERE id=?",
                    (earliest, record["id"]),
                )
                return None
        conn.executemany(
            "UPDATE statements SET is_current=0, valid_until=? WHERE id=?",
            [(timestamp, row["id"]) for row in conflicting],
        )
        conn.execute("UPDATE statements SET valid_from=? WHERE id=?", (timestamp, record["id"]))
        return conflicting[0]["id"]

    def resolve_conflict(
        self,
        statement_id: str,
        choice: str,
        conflicting_id: str | None = None,
        reviewer: str = "user",
    ) -> dict[str, Any]:
        """Atomically resolves a statement conflict with keep_new, keep_existing, keep_both, or reject_both."""
        from engramvault.knowledge.predicates import (
            normalize_predicate,
            normalized_value,
            predicate_policy,
        )

        if choice not in ("keep_new", "keep_existing", "keep_both", "reject_both"):
            raise ValueError("Invalid conflict resolution choice")
        result: dict[str, Any]
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            new_row = conn.execute("SELECT * FROM statements WHERE id=?", (statement_id,)).fetchone()
            if new_row is None:
                raise LookupError("Statement not found")
            new_rec = dict(new_row)
            other_id = conflicting_id or self._extract_conflicting_id(new_rec)
            other_rec = None
            if other_id and other_id != statement_id:
                fetched = conn.execute("SELECT * FROM statements WHERE id=?", (other_id,)).fetchone()
                if fetched is not None:
                    other_rec = dict(fetched)
            timestamp = now_iso()

            if choice == "keep_both":
                if other_rec is not None and self._is_boolean_contradiction(
                    new_rec, other_rec, normalize_predicate, normalized_value, predicate_policy
                ):
                    raise ValueError("Cannot keep both opposite boolean values for the same subject")
                for rec in (new_rec, other_rec):
                    if rec is None:
                        continue
                    conn.execute(
                        "UPDATE statements SET statement_type='FACT', is_current=1, valid_from=COALESCE(valid_from, ?), "
                        "valid_until=NULL, verification_status='USER_CONFIRMED', verified_at=?, verified_by=?, conflict_json=NULL WHERE id=?",
                        (timestamp, timestamp, reviewer, rec["id"]),
                    )
                    self._audit(conn, "statement", rec, "resolve_keep_both", reviewer, timestamp, "USER_CONFIRMED")
                result = {"choice": choice, "confirmed": [r["id"] for r in (new_rec, other_rec) if r], "rejected": []}
            elif choice == "reject_both":
                for rec in (new_rec, other_rec):
                    if rec is None:
                        continue
                    conn.execute(
                        "UPDATE statements SET verification_status='REJECTED', verified_at=?, verified_by=?, conflict_json=NULL WHERE id=?",
                        (timestamp, reviewer, rec["id"]),
                    )
                    self._audit(conn, "statement", rec, "resolve_reject_both", reviewer, timestamp, "REJECTED")
                result = {"choice": choice, "confirmed": [], "rejected": [r["id"] for r in (new_rec, other_rec) if r]}
            elif choice == "keep_existing":
                if other_rec is None:
                    raise LookupError("Conflicting statement not found")
                conn.execute(
                    "UPDATE statements SET verification_status='REJECTED', verified_at=?, verified_by=?, conflict_json=NULL WHERE id=?",
                    (timestamp, reviewer, new_rec["id"]),
                )
                self._audit(conn, "statement", new_rec, "resolve_keep_existing", reviewer, timestamp, "REJECTED")
                conn.execute(
                    "UPDATE statements SET statement_type='FACT', is_current=1, valid_from=COALESCE(valid_from, ?), "
                    "valid_until=NULL, verification_status='USER_CONFIRMED', verified_at=?, verified_by=?, conflict_json=NULL WHERE id=?",
                    (timestamp, timestamp, reviewer, other_rec["id"]),
                )
                self._audit(conn, "statement", other_rec, "resolve_keep_existing", reviewer, timestamp, "USER_CONFIRMED")
                result = {"choice": choice, "confirmed": [other_rec["id"]], "rejected": [new_rec["id"]]}
            else:
                # keep_new
                supersedes = other_rec["id"] if other_rec is not None else None
                if other_rec is not None:
                    conn.execute(
                        "UPDATE statements SET is_current=0, valid_until=COALESCE(valid_until, ?), conflict_json=NULL WHERE id=?",
                        (timestamp, other_rec["id"]),
                    )
                    self._audit(conn, "statement", other_rec, "resolve_keep_new_archive", reviewer, timestamp, other_rec["verification_status"])
                conn.execute(
                    "UPDATE statements SET statement_type='FACT', is_current=1, valid_from=COALESCE(valid_from, ?), "
                    "valid_until=NULL, supersedes_id=COALESCE(?, supersedes_id), verification_status='USER_CONFIRMED', "
                    "verified_at=?, verified_by=?, conflict_json=NULL WHERE id=?",
                    (timestamp, supersedes, timestamp, reviewer, new_rec["id"]),
                )
                self._audit(conn, "statement", new_rec, "resolve_keep_new", reviewer, timestamp, "USER_CONFIRMED")
                result = {"choice": choice, "confirmed": [new_rec["id"]], "archived": [supersedes] if supersedes else []}
        self._notify_mutated()
        return result

    @staticmethod
    def _extract_conflicting_id(record: dict) -> str | None:
        raw = record.get("conflict_json")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed.get("conflicting_id")
        except Exception:
            return None

    @staticmethod
    def _is_boolean_contradiction(
        a: dict, b: dict, normalize_predicate, normalized_value, predicate_policy
    ) -> bool:
        pa = normalize_predicate(a["predicate"])
        pb = normalize_predicate(b["predicate"])
        if pa != pb or predicate_policy(pa) != "boolean":
            return False
        va = normalized_value(a["object"], pa)
        vb = normalized_value(b["object"], pb)
        return {va, vb} == {"true", "false"}

    def _build_conflict_context(self, conn: sqlite3.Connection, meta: dict) -> dict[str, Any]:
        from engramvault.knowledge.predicates import (
            normalize_predicate,
            normalized_value,
            predicate_policy,
        )

        reason = ""
        conflicting_id = None
        if meta.get("conflict_json"):
            try:
                parsed = json.loads(meta["conflict_json"])
                conflicting_id = parsed.get("conflicting_id")
                reason = parsed.get("explanation") or parsed.get("reason") or parsed.get("conflicting_summary") or ""
            except Exception:
                reason = str(meta["conflict_json"])
        existing = None
        if conflicting_id and conflicting_id != meta["id"]:
            row = conn.execute(
                "SELECT id, subject, predicate, object, notes, author, verification_status FROM statements WHERE id=?",
                (conflicting_id,),
            ).fetchone()
            if row is not None:
                existing = dict(row)
        allows_keep_both = True
        if existing is not None:
            allows_keep_both = not self._is_boolean_contradiction(
                meta, existing, normalize_predicate, normalized_value, predicate_policy
            )
        return {"existing": existing, "allows_keep_both": allows_keep_both, "reason": reason}

    def pending_count(self, include_assistant_claims: bool = False) -> int:
        stmt_scope = "" if include_assistant_claims else " AND NOT (statement_type='CLAIM' AND author='assistant')"
        with self._get_connection() as conn:
            return int(
                conn.execute(f"""SELECT
                (SELECT COUNT(*) FROM statements WHERE is_current=1 AND verification_status IN ('PENDING','DISPUTED'){stmt_scope}) +
                (SELECT COUNT(*) FROM decisions WHERE verification_status IN ('PENDING','DISPUTED'))""").fetchone()[
                    0
                ]
            )

    def queue(
        self,
        item_type: str | None,
        stale_days: int,
        confidence_threshold: float,
        limit: int,
        offset: int,
        q: str | None = None,
        include_assistant_claims: bool = False,
        author: str | None = None,
    ) -> dict[str, Any]:
        from datetime import timedelta

        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, stale_days))).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        query = (q or "").strip()
        author_clean = (author or "").strip()
        stmt_scope = "" if include_assistant_claims else " AND NOT (statement_type='CLAIM' AND author='assistant')"
        stmt_author = " AND author=?" if author_clean else ""
        dec_author = " AND author=?" if author_clean else ""
        stmt_search = (
            " AND (subject LIKE ? OR predicate LIKE ? OR object LIKE ? OR COALESCE(notes,'') LIKE ?)"
            if query
            else ""
        )
        dec_search = (
            " AND (topic LIKE ? OR decision_text LIKE ?)"
            if query
            else ""
        )
        like = f"%{query}%"
        a_param = (author_clean,) if author_clean else ()
        s_params = (*a_param, *((like, like, like, like) if query else ()))
        d_params = (*a_param, *((like, like) if query else ()))
        candidates = f"""
            WITH candidates AS (
                SELECT id, 'statement' kind, 'conflict' item_type, valid_from created_at, 1 priority
                FROM statements WHERE is_current=1 AND verification_status<>'REJECTED'{stmt_scope}{stmt_author}{stmt_search}
                    AND (verification_status='DISPUTED' OR COALESCE(conflict_json,'')<>'')
                UNION ALL SELECT id, 'decision', 'conflict', decided_at, 1
                FROM decisions WHERE verification_status='DISPUTED'{dec_author}{dec_search}
                UNION ALL SELECT id, 'decision', 'stale_decision', decided_at, 2
                FROM decisions WHERE status='EVALUATING' AND verification_status<>'REJECTED' AND decided_at<=?{dec_author}{dec_search}
                UNION ALL SELECT id, 'statement', 'low_confidence', valid_from, 3
                FROM statements WHERE is_current=1 AND verification_status IN ('PENDING','DISPUTED'){stmt_scope}{stmt_author}{stmt_search} AND confidence<?
                UNION ALL SELECT id, 'statement', 'pending_verification', valid_from, 4
                FROM statements WHERE is_current=1 AND verification_status IN ('PENDING','DISPUTED'){stmt_scope}{stmt_author}{stmt_search}
                UNION ALL SELECT id, 'decision', 'pending_verification', decided_at, 4
                FROM decisions WHERE verification_status IN ('PENDING','DISPUTED'){dec_author}{dec_search}
            )
        """
        params = (*s_params, *d_params, cutoff, *d_params, *s_params, float(confidence_threshold), *s_params, *d_params)
        with self._get_connection() as conn:
            counts_by_type = dict(
                conn.execute(
                    candidates + " SELECT item_type, COUNT(*) FROM candidates GROUP BY item_type", params
                )
            )
            unique = " SELECT kind, id FROM candidates GROUP BY kind,id"
            total = conn.execute(
                candidates + " SELECT COUNT(*) FROM (" + unique + ")", params
            ).fetchone()[0]
            counts = {
                "conflicts": counts_by_type.get("conflict", 0),
                "stale_decisions": counts_by_type.get("stale_decision", 0),
                "low_confidence": counts_by_type.get("low_confidence", 0),
                "pending_verification": counts_by_type.get("pending_verification", 0),
                "total": total,
            }
            if item_type in (None, "", "all"):
                rows = conn.execute(
                    candidates
                    + " SELECT * FROM (SELECT *, ROW_NUMBER() OVER(PARTITION BY kind,id ORDER BY priority) AS rn FROM candidates) WHERE rn=1 ORDER BY priority,created_at DESC,id LIMIT ? OFFSET ?",
                    (*params, limit, offset),
                ).fetchall()
                filtered_total = total
            else:
                rows = conn.execute(
                    candidates
                    + " SELECT * FROM candidates WHERE item_type=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                    (*params, item_type, limit, offset),
                ).fetchall()
                filtered_total = counts_by_type.get(item_type, 0)
            records = {}
            for kind, table in (("statement", "statements"), ("decision", "decisions")):
                ids = [row["id"] for row in rows if row["kind"] == kind]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    for record in conn.execute(
                        f"SELECT * FROM {table} WHERE id IN ({placeholders})", ids
                    ):
                        rec_dict = dict(record)
                        rec_dict.pop("embedding", None)
                        records[(kind, record["id"])] = rec_dict
            items = []
            for row in rows:
                kind = row["kind"]
                meta = records[(kind, row["id"])]
                title = (
                    f"{meta['subject']} · {meta['predicate']}" if kind == "statement" else meta["topic"]
                )
                entry = {
                    "item_type": row["item_type"],
                    "record_kind": kind,
                    "id": row["id"],
                    "title": title,
                    "detail": meta.get("object", meta.get("decision_text")),
                    "created_at": row["created_at"],
                    "metadata": meta,
                }
                if kind == "statement" and row["item_type"] == "conflict":
                    entry["conflict_context"] = self._build_conflict_context(conn, meta)
                items.append(entry)
        return {
            "status": "success",
            "counts": counts,
            "filtered_total": filtered_total,
            "limit": limit,
            "offset": offset,
            "stale_days": stale_days,
            "confidence_threshold": confidence_threshold,
            "items": items,
        }
