"""Knowledge verification, review queue, predicate rules and atomic replacement (#39–#44)."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from engramvault.db.engine import SCHEMA_PATH, Database
from engramvault.db.models import StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.web.app import create_app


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
    assert Database(path).get_schema_version() == 2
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
            "params": {"name": "memoria_remember_fact", "arguments": args},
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
            "params": {"name": "memoria_remember_fact", "arguments": {"subject": " "}},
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

        def synthesize_answer(self, query, facts, chunks, lang):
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
