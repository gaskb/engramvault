"""Shared, validated agent memory proposals for REST and MCP."""

import json
import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field

from engramvault.db.engine import Database, utc_now_iso
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.extractor import guess_category


class RememberRequest(BaseModel):
    record_type: Literal["fact", "claim", "decision"] = "fact"
    subject: Optional[str] = Field(default=None, max_length=512)
    predicate: str = Field(default="owned_by_user", max_length=256)
    object_value: Optional[str] = Field(default=None, max_length=4000)
    category: Optional[str] = Field(default=None, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=2000)
    topic: Optional[str] = Field(default=None, max_length=512)
    decision_text: Optional[str] = Field(default=None, max_length=4000)
    status: Literal["ADOPTED", "EVALUATING", "SUPERSEDED", "ABANDONED"] = "ADOPTED"


def _required(value: Optional[str], name: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def _result(record: dict, duplicate: dict, kind: str) -> dict:
    return {
        "status": "success",
        "id": record["id"],
        "record_type": kind,
        "verification_status": record.get("verification_status", "PENDING"),
        "deduplicated": duplicate.get("is_duplicate", False),
        "dedup_status": "deduplicated" if duplicate.get("is_duplicate") else "created",
        "similarity": duplicate.get("similarity", 0),
        "match_type": duplicate.get("match_type", "none"),
    }


def remember(db: Database, payload: RememberRequest, trusted: bool = False) -> dict:
    if payload.record_type == "decision" or (payload.topic and payload.decision_text):
        return _remember_decision(db, payload, trusted)
    return _remember_statement(db, payload, trusted)


def _remember_statement(db: Database, payload: RememberRequest, trusted: bool) -> dict:
    subject = _required(payload.subject, "subject")
    predicate = _required(payload.predicate, "predicate")
    value = _required(payload.object_value, "object_value")
    kind = payload.record_type.upper()
    category = payload.category or guess_category(subject, db=db)
    conflict = detect_contradiction(db, subject, predicate, value, kind, category)
    duplicate = find_duplicate_statement(db, subject, predicate, value, kind)
    if conflict.get("has_conflict") and duplicate.get("match_type") == "semantic":
        duplicate = {"is_duplicate": False}
    if duplicate["is_duplicate"]:
        record = duplicate["existing_record"]
        if record.get("verification_status") != "REJECTED":
            return {
                **_result(record, duplicate, kind.lower()),
                "subject": subject,
                "predicate": predicate,
                "object_value": value,
                "category": category,
                "conflict": conflict,
            }
    state = "DISPUTED" if conflict.get("has_conflict") else "PENDING"
    statement = StatementRecord(
        id=str(uuid.uuid4()),
        entity_id=db.upsert_entity(subject, category),
        statement_type=kind,
        subject=subject,
        predicate=predicate,
        object=value,
        author="agent",
        confidence=1.0,
        valid_from=utc_now_iso(),
        notes=payload.notes or "Agent memory proposal",
        verification_status=state,
        conflict_json=json.dumps(conflict) if conflict.get("has_conflict") else None,
    )
    inserted_id = db.insert_statement(statement, deduplicate=True)
    if inserted_id != statement.id:
        with db.get_connection() as conn:
            existing = dict(
                conn.execute("SELECT * FROM statements WHERE id=?", (inserted_id,)).fetchone()
            )
        return {
            **_result(
                existing, {"is_duplicate": True, "similarity": 1.0, "match_type": "exact"}, kind.lower()
            ),
            "subject": subject,
            "predicate": predicate,
            "object_value": value,
            "category": category,
            "conflict": conflict,
        }
    # Trusted callers may confirm nonconflicting facts; replacements always require human review.
    if trusted and kind == "FACT" and state == "PENDING":
        try:
            state = db.verification.review(
                "statement", statement.id, "confirm", "authorized_agent", allow_supersede=False
            )["verification_status"]
        except ValueError:
            # A concurrent accepted fact may have appeared since initial conflict detection.
            state = "PENDING"
    return {
        **_result({"id": statement.id, "verification_status": state}, {}, kind.lower()),
        "subject": subject,
        "predicate": predicate,
        "object_value": value,
        "category": category,
        "conflict": conflict,
    }


def _remember_decision(db: Database, payload: RememberRequest, trusted: bool) -> dict:
    topic = _required(payload.topic, "topic")
    text = _required(payload.decision_text, "decision_text")
    duplicate = find_duplicate_decision(db, topic, text, payload.status)
    if (
        duplicate["is_duplicate"]
        and duplicate["existing_record"].get("verification_status") != "REJECTED"
    ):
        return {
            **_result(duplicate["existing_record"], duplicate, "decision"),
            "topic": topic,
            "decision_text": text,
        }
    decision = DecisionRecord(
        id=str(uuid.uuid4()),
        topic=topic,
        decision_text=text,
        status=payload.status,
        decided_at=utc_now_iso(),
        author="agent",
        verification_status="PENDING",
    )
    inserted_id = db.insert_decision(decision, deduplicate=True)
    if inserted_id != decision.id:
        with db.get_connection() as conn:
            existing = dict(
                conn.execute("SELECT * FROM decisions WHERE id=?", (inserted_id,)).fetchone()
            )
        return {
            **_result(
                existing, {"is_duplicate": True, "similarity": 1.0, "match_type": "exact"}, "decision"
            ),
            "topic": topic,
            "decision_text": text,
        }
    state = (
        db.verification.review("decision", decision.id, "confirm", "authorized_agent")[
            "verification_status"
        ]
        if trusted
        else "PENDING"
    )
    return {
        **_result({"id": decision.id, "verification_status": state}, {}, "decision"),
        "topic": topic,
        "decision_text": text,
    }
