"""Knowledge verification, review queue, predicate rules and atomic replacement (#39–#44)."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from engramvault.db.engine import SCHEMA_PATH, Database
from engramvault.db.models import StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.query_planner import QueryPlanner
from legacy_app_fixture import create_legacy_app as create_app


def insert(db, key, predicate, value, author="user", state=None, kind="FACT", subject="Server"):
    return db.insert_statement(
        StatementRecord(key, None, kind, subject, predicate, value, author, verification_status=state)
    )


def test_legacy_verification_migration(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA_PATH.read_text())
        for key, author, kind in [
            ("manual", "user", "FACT"),
            ("agent", "agent", "FACT"),
            ("assistant", "assistant", "CLAIM"),
        ]:
            conn.execute(
                "INSERT INTO statements (id,statement_type,subject,predicate,object,author) VALUES (?,?,?,?,?,?)",
                (key, kind, key, "uses", "SQLite", author),
            )
        conn.execute("PRAGMA user_version=1")
    db = Database(path)
    values = {row["id"]: row["verification_status"] for row in db.get_statements()}
    assert values == {"manual": "USER_CONFIRMED", "agent": "PENDING", "assistant": "PENDING"}
    from engramvault.db.migrations import LATEST_SCHEMA_VERSION
    assert Database(path).get_schema_version() == LATEST_SCHEMA_VERSION
    assert [row["id"] for row in db.get_statements(trusted_only=True)] == ["manual"]


def test_agent_rest_mcp_and_curator(tmp_path, monkeypatch):
    monkeypatch.delenv("ENGRAMVAULT_TRUSTED_WRITE_TOKEN", raising=False)
    app = create_app(tmp_path / "auth.db")
    manager = app.state.security_mgr
    manager.update_config(
        api_token_required=True, custom_api_token="test-agent", web_password="curator-secret"
    )
    agent = TestClient(app)
    headers = {"Authorization": "Bearer test-agent"}
    args = {"subject": "Server", "predicate": "owned_by_user", "object_value": "true"}
    rest = agent.post("/api/v1/agent/remember", headers=headers, json=args).json()
    mcp = agent.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "engramvault_remember_fact", "arguments": args},
        },
    ).json()["result"]["structuredContent"]
    assert rest["verification_status"] == mcp["verification_status"] == "PENDING"
    assert rest["id"] == mcp["id"]
    request = {"action": "confirm", "items": [{"kind": "statement", "id": rest["id"]}]}
    assert agent.post("/api/curation/review", headers=headers, json=request).status_code == 403
    assert agent.get("/api/v1/agent/context", headers=headers).json()["facts_count"] == 0
    human = TestClient(app)
    assert human.post("/api/auth/login", json={"password": "curator-secret"}).status_code == 200
    queue = human.get("/api/curation/review-queue?item_type=pending_verification").json()
    assert queue["counts"]["pending_verification"] == 1
    assert (
        human.post("/api/curation/review", json=request).json()["items"][0]["verification_status"]
        == "USER_CONFIRMED"
    )
    assert agent.get("/api/v1/agent/context", headers=headers).json()["facts_count"] == 1
    assert human.get("/api/curation/review-queue").json()["counts"]["pending_verification"] == 0
    invalid = agent.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "engramvault_remember_fact", "arguments": {"subject": " "}},
        },
    ).json()
    assert invalid["result"]["isError"]


def test_predicate_policy_and_atomic_review(tmp_path):
    db = Database(tmp_path / "review.db")
    insert(db, "uses", "uses", "Docker")
    assert not detect_contradiction(db, "Server", "uses", "Homebrew")["has_conflict"]
    insert(db, "old", "primary_db", "SQLite")
    assert detect_contradiction(db, "SERVER", "main-db", "PostgreSQL")["has_conflict"]
    insert(db, "candidate", "primary_db", "PostgreSQL", "agent", "DISPUTED")
    with db.get_connection() as conn:
        conn.execute(
            "CREATE TRIGGER fail_verify BEFORE UPDATE OF verification_status ON statements WHEN NEW.id='candidate' BEGIN SELECT RAISE(ABORT,'simulated failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.verification.review("statement", "candidate", "confirm")
    assert {row["id"] for row in db.get_statements(trusted_only=True)} == {"uses", "old"}
    with db.get_connection() as conn:
        conn.execute("DROP TRIGGER fail_verify")
    accepted = db.verification.review("statement", "candidate", "confirm")
    assert accepted["supersedes_id"] == "old"
    rows = {row["id"]: row for row in db.get_statements()}
    assert rows["old"]["is_current"] == 0
    assert rows["old"]["valid_until"] == rows["candidate"]["valid_from"]
    insert(db, "third", "primary_db", "DuckDB", "agent", "PENDING")
    insert(db, "fourth", "primary_db", "MariaDB", "agent", "PENDING")
    with ThreadPoolExecutor(2) as pool:
        list(
            pool.map(
                lambda key: db.verification.review("statement", key, "confirm"), ["third", "fourth"]
            )
        )
    assert len(db.get_statements(predicate="primary_db", trusted_only=True)) == 1


def test_edit_reject_and_ownership_filter(tmp_path):
    app = create_app(tmp_path / "inventory.db")
    db = app.state.db
    insert(db, "positive", "owned_by_user", " YES ", subject="Laptop")
    insert(db, "negative", "owned_by_user", "false", subject="Sold desktop")
    insert(db, "pending", "owned_by_user", "true", "agent", "PENDING", subject="Unverified")
    insert(db, "claim", "owned_by_user", "true", "assistant", "PENDING", "CLAIM", "Claim")
    client = TestClient(app)
    edit = client.post(
        "/api/curation/review",
        json={"action": "edit", "items": [{"kind": "statement", "id": "pending", "value": "false"}]},
    ).json()
    assert edit["items"][0]["verification_status"] == "PENDING"
    reject = client.post(
        "/api/curation/review",
        json={
            "action": "reject",
            "items": [{"kind": "statement", "id": "pending"}, {"kind": "statement", "id": "missing"}],
        },
    ).json()
    assert reject["status"] == "partial"
    planner = QueryPlanner(db)
    assert [fact["subject"] for fact in planner.execute_structured("What do I own?")["facts"]] == [
        "Laptop"
    ]
    assert [fact["subject"] for fact in planner.execute_synthetic("What laptop do I own?")["facts"]] == [
        "Laptop"
    ]


def test_trusted_write_requires_separate_credential_and_never_replaces(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAMVAULT_TRUSTED_WRITE_TOKEN", "separate-secret")
    app = create_app(tmp_path / "trusted.db")
    app.state.security_mgr.update_config(
        api_token_required=True, custom_api_token="ordinary", web_password="human-password"
    )
    client = TestClient(app)
    ordinary = {"Authorization": "Bearer ordinary"}
    trusted = {**ordinary, "X-EngramVault-Trusted-Write-Token": "separate-secret"}
    first = client.post(
        "/api/v1/agent/remember",
        headers=trusted,
        json={"subject": "Server", "predicate": "version", "object_value": "8"},
    ).json()
    assert first["verification_status"] == "AUTHORIZED_AGENT"
    second = client.post(
        "/api/v1/agent/remember",
        headers=trusted,
        json={"subject": "Server", "predicate": "version", "object_value": "9"},
    ).json()
    assert second["verification_status"] == "DISPUTED"
    assert app.state.db.get_statements(trusted_only=True)[0]["id"] == first["id"]
    assert (
        client.post(
            "/api/security/config", headers=ordinary, json={"web_password": "attacker"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/curation/review",
            headers=trusted,
            json={"action": "confirm", "items": [{"kind": "statement", "id": second["id"]}]},
        ).status_code
        == 403
    )


def test_provider_synthesis_only_receives_trusted_positive_inventory(tmp_path):
    db = Database(tmp_path / "provider.db")
    insert(db, "yes", "owned_by_user", "true", subject="Desktop")
    insert(db, "no", "owned_by_user", "false", subject="Sold laptop")
    insert(db, "agent", "owned_by_user", "true", "agent", "PENDING", subject="Unknown")

    class CaptureProvider:
        provider_name = "mock"

        def is_configured(self):
            return True

        def synthesize_answer(self, query, facts, chunks, lang, evidence=None, context_omitted=0):
            assert [item["subject"] for item in facts] == ["Desktop"]
            return "Desktop"

    planner = QueryPlanner(db, llm=CaptureProvider())
    assert planner.execute_synthetic("What do I own?")["answer"] == "Desktop"


def test_agent_upload_cannot_manufacture_verified_source(tmp_path):
    app = create_app(tmp_path / "agent_upload.db")
    app.state.security_mgr.update_config(
        api_token_required=True, custom_api_token="ordinary", web_password="curator-secret"
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer ordinary"}
    response = client.post(
        "/api/ingest",
        headers=headers,
        files={
            "file": (
                "session.md",
                b"# Session\n\n**User**: Nel mio setup ho Audient iD22.",
                "text/markdown",
            )
        },
        data={"provider": "auto"},
    )
    assert response.status_code == 200
    facts = app.state.db.get_statements(statement_type="FACT")
    assert facts and all(fact["verification_status"] == "PENDING" for fact in facts)
    assert app.state.db.get_statements(trusted_only=True) == []


def test_edited_conflict_is_recomputed_before_confirmation(tmp_path):
    db = Database(tmp_path / "edited-conflict.db")
    insert(db, "old", "primary_db", "SQLite")
    change = insert(db, "change", "primary_db", "DuckDB", "agent", "PENDING")
    contested = db.verification.review("statement", change, "edit", value="PostgreSQL")
    assert contested["verification_status"] == "DISPUTED"
    assert (
        "PostgreSQL"
        in db.verification.queue("conflict", 30, 0.7, 10, 0)["items"][0]["metadata"]["conflict_json"]
    )
    corrected = db.verification.review("statement", change, "edit", value="SQLite")
    assert corrected["verification_status"] == "PENDING"
    assert db.verification.queue("conflict", 30, 0.7, 10, 0)["counts"]["conflicts"] == 0


def test_active_decisions_are_filtered_before_context_limit(tmp_path):
    from engramvault.db.models import DecisionRecord

    db = Database(tmp_path / "context-limit.db")
    db.insert_decision(
        DecisionRecord(
            "verified-old", "Adopt stable DB", "Use SQLite", "ADOPTED", "2025-01-01T00:00:00Z"
        )
    )
    for i in range(5):
        db.insert_decision(
            DecisionRecord(
                f"pending-{i}",
                f"Proposal {i}",
                "Potential change",
                "ADOPTED",
                "2026-01-01T00:00:00Z",
                author="agent",
            )
        )
    result = db.build_agent_context(max_decisions=1)
    assert [row["id"] for row in result["decisions"]] == ["verified-old"]


def test_verified_evidence_cannot_be_overwritten_by_agent_sync(tmp_path):
    from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
    from engramvault.db.models import DecisionRecord

    db = Database(tmp_path / "evidence.db")

    def transcript(*texts):
        return NormalizedConversation(
            assistant="chatgpt",
            title="Test",
            date="2026-01-01T00:00:00Z",
            external_ref="evidence",
            messages=[NormalizedMessage(role="user", text=t) for t in texts],
        )

    original = transcript("I use SQLite.")
    cid = db.insert_conversation_with_chunks(original, [(0, "I use SQLite.", None)])
    mid = db.get_conversation(cid)["messages"][0]["id"]
    db.insert_statement(
        StatementRecord(
            "fact",
            None,
            "FACT",
            "Server",
            "primary_db",
            "SQLite",
            "user",
            source_message_id=mid,
            source_conversation_id=cid,
            verification_status="SOURCE_VERIFIED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            "decision",
            "Database",
            "SQLite",
            "ADOPTED",
            "2026-01-01T00:00:00Z",
            source_message_id=mid,
            source_conversation_id=cid,
            verification_status="SOURCE_VERIFIED",
        )
    )
    with pytest.raises(ValueError, match="cannot modify"):
        db.update_conversation_with_chunks(
            cid, transcript("I use PostgreSQL."), [(0, "I use PostgreSQL.", None)], append_only=True
        )
    assert db.get_conversation(cid)["messages"][0]["content"] == "I use SQLite."
    assert db.get_statements(trusted_only=True)[0]["id"] == "fact"
    db.update_conversation_with_chunks(
        cid,
        transcript("I use SQLite.", "A new message."),
        [(0, "I use SQLite.", None), (1, "A new message.", None)],
        append_only=True,
    )
    assert len(db.get_conversation(cid)["messages"]) == 2
    db.update_conversation_with_chunks(
        cid, transcript("I use PostgreSQL."), [(0, "I use PostgreSQL.", None)]
    )
    assert db.get_statements(trusted_only=True) == []
    assert db.get_statements()[0]["verification_status"] == "DISPUTED"
    assert db.get_decisions()[0]["verification_status"] == "DISPUTED"
    assert db.get_curation_review_queue("conflict")["counts"]["conflicts"] == 2
    with db.get_connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM verification_events WHERE action='source_changed'"
            ).fetchone()[0]
            == 2
        )


def test_legacy_backfill_requires_matching_evidence_and_flags_conflicts(tmp_path):
    path = tmp_path / "legacy-evidence.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA_PATH.read_text())
        conn.execute(
            "INSERT INTO conversations (id,provider,title,created_at,content_hash) VALUES ('c','chatgpt','Example','2026-01-01','hash')"
        )
        conn.execute(
            "INSERT INTO messages (id,conversation_id,role,content,ts,sequence_order) VALUES ('m','c','user','Nel mio setup ho Audient iD22. Non possiedo RME Fireface.','2026-01-01',0)"
        )
        for rid, subject, author in [
            ("match", "Audient iD22", "user"),
            ("mismatch", "RME Fireface", "user"),
            ("agent", "Audient iD22", "agent"),
        ]:
            conn.execute(
                "INSERT INTO statements (id,statement_type,subject,predicate,object,author,source_message_id,source_conversation_id,notes) VALUES (?, 'FACT', ?, 'owned_by_user', 'true', ?, 'm', 'c', ?)",
                (rid, subject, author, "Dichiarato dall'utente"),
            )
        for rid, val in [("one", "8"), ("two", "9")]:
            conn.execute(
                "INSERT INTO statements (id,statement_type,subject,predicate,object,author) VALUES (?, 'FACT','Server','version',?,'user')",
                (rid, val),
            )
        conn.execute("PRAGMA user_version=1")
    db = Database(path)
    rows = {r["id"]: r for r in db.get_statements()}
    assert rows["match"]["verification_status"] == "SOURCE_VERIFIED"
    assert rows["mismatch"]["verification_status"] == rows["agent"]["verification_status"] == "PENDING"
    assert rows["one"]["verification_status"] == rows["two"]["verification_status"] == "DISPUTED"


def test_abandoned_decision_is_not_verified_as_adopted(tmp_path):
    from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
    from engramvault.knowledge.extractor import KnowledgeExtractor

    db = Database(tmp_path / "abandoned.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Decision",
        date="2026-01-01T00:00:00Z",
        external_ref="abandoned",
        messages=[NormalizedMessage(role="user", text="Ho scartato PostgreSQL per il progetto.")],
    )
    cid = db.insert_conversation_with_chunks(conv, [(0, conv.messages[0].text, None)])
    KnowledgeExtractor(db).extract_from_conversation(conv, cid, db.get_conversation(cid)["messages"])
    decisions = db.get_decisions()
    assert decisions and all(d["status"] == "ABANDONED" for d in decisions)
    assert db.build_agent_context()["decisions_count"] == 0
