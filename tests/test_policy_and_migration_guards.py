"""Regression guards for Web API scope policy and legacy v1->latest SQLite migrations."""

import json
import sqlite3

from engramvault.db.engine import SCHEMA_PATH, Database
from engramvault.db.migrations import LATEST_SCHEMA_VERSION
from engramvault.security.credentials import ADMIN, CURATE, READ, WRITE
from engramvault.security.policy import web_api_scope
from engramvault.web.app import create_app


_EXPECTED_WEB_API_SCOPES = {
    # Admin endpoints
    ("POST", "/api/admin/backup"): ADMIN,
    ("GET", "/api/admin/backups"): ADMIN,
    ("POST", "/api/embeddings/reindex"): ADMIN,
    ("POST", "/api/enrich/start"): ADMIN,
    ("POST", "/api/enrich/stop"): ADMIN,
    ("POST", "/api/i18n/lang"): ADMIN,
    ("POST", "/api/ingest/scan"): ADMIN,
    ("POST", "/api/jev/config"): ADMIN,
    ("GET", "/api/jev/status"): ADMIN,
    ("POST", "/api/jev/test"): ADMIN,
    ("GET", "/api/onboarding/mcp-config"): ADMIN,
    ("POST", "/api/security/config"): ADMIN,
    ("GET", "/api/security/credentials"): ADMIN,
    ("POST", "/api/security/credentials"): ADMIN,
    ("DELETE", "/api/security/credentials/{credential_id}"): ADMIN,
    ("GET", "/api/security/status"): ADMIN,
    ("POST", "/api/security/token/generate"): ADMIN,
    ("POST", "/api/seed"): ADMIN,
    ("GET", "/api/settings"): ADMIN,
    ("POST", "/api/settings"): ADMIN,
    ("GET", "/api/settings/models"): ADMIN,
    ("POST", "/api/settings/models"): ADMIN,
    ("POST", "/api/settings/models/refresh"): ADMIN,
    ("POST", "/api/settings/test"): ADMIN,
    ("POST", "/api/themes"): ADMIN,
    ("POST", "/api/themes/active"): ADMIN,
    ("DELETE", "/api/themes/{theme_id}"): ADMIN,
    # Write endpoints
    ("POST", "/api/ingest"): WRITE,
    # Curate endpoints
    ("DELETE", "/api/conversations/{conv_id}"): CURATE,
    ("POST", "/api/curation/entities/merge"): CURATE,
    ("POST", "/api/curation/review"): CURATE,
    ("POST", "/api/curation/review/resolve-conflict"): CURATE,
    ("POST", "/api/decisions"): CURATE,
    ("DELETE", "/api/decisions/{dec_id}"): CURATE,
    ("PATCH", "/api/decisions/{dec_id}"): CURATE,
    ("DELETE", "/api/entities/{entity_id}"): CURATE,
    ("PATCH", "/api/entities/{entity_id}"): CURATE,
    ("POST", "/api/relations"): CURATE,
    ("DELETE", "/api/relations/{rel_id}"): CURATE,
    ("POST", "/api/statements"): CURATE,
    ("DELETE", "/api/statements/{stmt_id}"): CURATE,
    ("PATCH", "/api/statements/{stmt_id}"): CURATE,
    ("POST", "/api/memory-blocks"): CURATE,
    ("PATCH", "/api/memory-blocks/{label}"): CURATE,
    ("DELETE", "/api/memory-blocks/{label}"): CURATE,
    # Read endpoints
    ("GET", "/api/categories"): READ,
    ("GET", "/api/conversations"): READ,
    ("GET", "/api/conversations/{conv_id}"): READ,
    ("GET", "/api/curation/entities/duplicates"): READ,
    ("GET", "/api/curation/review-queue"): READ,
    ("GET", "/api/decisions"): READ,
    ("GET", "/api/embeddings/status"): READ,
    ("GET", "/api/enrich/status"): READ,
    ("GET", "/api/entities"): READ,
    ("GET", "/api/memory-blocks"): READ,
    ("GET", "/api/memory-blocks/{label}"): READ,
    ("GET", "/api/memory-blocks/{label}/draft-updates"): READ,
    ("POST", "/api/query"): READ,
    ("GET", "/api/relations"): READ,
    ("POST", "/api/statements/check-conflict"): READ,
    ("GET", "/api/stats"): READ,
    ("GET", "/api/timeline"): READ,
}


def test_every_web_api_route_has_explicit_scope_classification(tmp_path):
    """Fail if a new /api route is added without explicit web_api_scope() review."""
    app = create_app(tmp_path / "policy_guard.db")
    discovered = {}
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith("/api/"):
            continue
        if path == "/api/health" or path.startswith(("/api/auth/", "/api/v1/agent/")):
            continue
        for method in methods:
            verb = method.upper()
            if path == "/api/i18n" or (path == "/api/themes" and verb == "GET"):
                continue
            discovered[(verb, path)] = web_api_scope(path, verb)

    assert discovered == _EXPECTED_WEB_API_SCOPES


def test_m002_legacy_v1_source_evidence_and_conflict_backfill(tmp_path):
    """Protect _m002_knowledge_verification against future extractor/predicate drift."""
    db_path = tmp_path / "legacy_v1_populated.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO conversations(id, provider, title, created_at, content_hash) "
            "VALUES ('c1', 'chatgpt', 'Legacy', '2026-01-01T00:00:00Z', 'hash_legacy_c1')"
        )
        conn.execute(
            "INSERT INTO messages(id, conversation_id, role, content, ts, sequence_order) "
            "VALUES ('m1', 'c1', 'user', 'Ho un Mini PC Beelink con Proxmox.', '2026-01-01T00:00:00Z', 1)"
        )
        # 1. Manual user fact -> USER_CONFIRMED
        conn.execute(
            "INSERT INTO statements(id, statement_type, subject, predicate, object, author) "
            "VALUES ('s_manual', 'FACT', 'Homelab', 'uses', 'Docker', 'user')"
        )
        # 2. Conflicting singleton legacy facts -> both DISPUTED (LEGACY_CONTRADICTION)
        conn.execute(
            "INSERT INTO statements(id, statement_type, subject, predicate, object, author, is_current) "
            "VALUES ('s_db1', 'FACT', 'Server', 'primary_db', 'SQLite', 'user', 1)"
        )
        conn.execute(
            "INSERT INTO statements(id, statement_type, subject, predicate, object, author, is_current) "
            "VALUES ('s_db2', 'FACT', 'Server', 'primary_db', 'PostgreSQL', 'user', 1)"
        )
        # 3. Agent fact without confirmation -> stays PENDING
        conn.execute(
            "INSERT INTO statements(id, statement_type, subject, predicate, object, author) "
            "VALUES ('s_agent', 'FACT', 'Server', 'runs', 'Nginx', 'agent')"
        )
        conn.execute("PRAGMA user_version = 1")

    db = Database(db_path)
    assert db.get_schema_version() == LATEST_SCHEMA_VERSION

    by_id = {row["id"]: row for row in db.get_statements()}
    assert by_id["s_manual"]["verification_status"] == "USER_CONFIRMED"
    assert by_id["s_agent"]["verification_status"] == "PENDING"
    assert by_id["s_db1"]["verification_status"] == "DISPUTED"
    assert by_id["s_db2"]["verification_status"] == "DISPUTED"
    assert json.loads(by_id["s_db1"]["conflict_json"])["conflict_type"] == "LEGACY_CONTRADICTION"
    assert json.loads(by_id["s_db2"]["conflict_json"])["conflict_type"] == "LEGACY_CONTRADICTION"


def test_review_queue_excludes_assistant_claims_by_default_and_supports_search(tmp_path):
    """Encyclopedic assistant CLAIMs must not flood the Review Queue unless opted in."""
    from fastapi.testclient import TestClient
    from engramvault.db.models import DecisionRecord, StatementRecord

    app = create_app(tmp_path / "review_filter.db")
    db = app.state.db
    db.insert_statement(
        StatementRecord(
            id="st-fact-proxmox",
            entity_id=None,
            statement_type="FACT",
            subject="Homelab",
            predicate="uses",
            object="Proxmox VE",
            author="user",
            notes="Hypervisor principale del server",
            verification_status="PENDING",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="st-claim-encyclopedic",
            entity_id=None,
            statement_type="CLAIM",
            subject="Second Deal",
            predicate="feature",
            object="card mechanic technique",
            author="assistant",
            verification_status="PENDING",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="dec-github-privacy",
            topic="GitHub Email Privacy",
            decision_text="Keep personal email private on GitHub",
            status="ADOPTED",
            verification_status="PENDING",
        )
    )

    assert db.verification.pending_count() == 2
    assert db.verification.pending_count(include_assistant_claims=True) == 3

    app.state.security_mgr.update_config(
        api_token_required=True, custom_api_token="ev_review_filter_token"
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer ev_review_filter_token"}

    # Default queue hides assistant CLAIM
    default_q = client.get("/api/curation/review-queue", headers=headers).json()
    default_ids = {item["id"] for item in default_q["items"]}
    assert default_ids == {"st-fact-proxmox", "dec-github-privacy"}
    assert default_q["counts"]["pending_verification"] == 2

    # Opt-in includes assistant CLAIM
    with_claims = client.get(
        "/api/curation/review-queue?include_assistant_claims=true", headers=headers
    ).json()
    assert {item["id"] for item in with_claims["items"]} == {
        "st-fact-proxmox",
        "st-claim-encyclopedic",
        "dec-github-privacy",
    }

    # Search by notes or topic
    by_note = client.get("/api/curation/review-queue?q=Hypervisor", headers=headers).json()
    assert [item["id"] for item in by_note["items"]] == ["st-fact-proxmox"]

    by_topic = client.get("/api/curation/review-queue?q=GitHub", headers=headers).json()
    assert [item["id"] for item in by_topic["items"]] == ["dec-github-privacy"]


def test_resolve_conflict_endpoint_all_choices_and_boolean_guard(tmp_path):
    """Test atomic conflict resolution (keep_new, keep_existing, keep_both, reject_both) and author filter."""
    from fastapi.testclient import TestClient
    from engramvault.db.models import StatementRecord

    app = create_app(tmp_path / "resolve_conflict.db")
    db = app.state.db
    app.state.security_mgr.update_config(
        web_password="curator-password", api_token_required=True, custom_api_token="agent-tok"
    )
    curator = TestClient(app)
    assert curator.post("/api/auth/login", json={"password": "curator-password"}).status_code == 200

    # 1. Non-boolean conflict (SQLite vs PostgreSQL) -> keep_both MUST succeed
    db.insert_statement(
        StatementRecord(
            id="db-sqlite",
            entity_id=None,
            statement_type="FACT",
            subject="EngramVault",
            predicate="primary_db",
            object="SQLite",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="db-pg",
            entity_id=None,
            statement_type="FACT",
            subject="EngramVault",
            predicate="primary_db",
            object="PostgreSQL",
            author="agent",
            verification_status="DISPUTED",
            conflict_json=json.dumps({"has_conflict": True, "conflicting_id": "db-sqlite"}),
        )
    )
    q = curator.get("/api/curation/review-queue?item_type=conflict&author=agent").json()
    assert len(q["items"]) == 1
    assert q["items"][0]["conflict_context"]["existing"]["id"] == "db-sqlite"
    assert q["items"][0]["conflict_context"]["allows_keep_both"] is True

    res_both = curator.post(
        "/api/curation/review/resolve-conflict",
        json={"statement_id": "db-pg", "conflicting_id": "db-sqlite", "choice": "keep_both"},
    )
    assert res_both.status_code == 200
    by_id = {r["id"]: r for r in db.get_statements()}
    assert by_id["db-sqlite"]["verification_status"] == "USER_CONFIRMED"
    assert by_id["db-pg"]["verification_status"] == "USER_CONFIRMED"
    assert by_id["db-sqlite"]["is_current"] == 1 and by_id["db-pg"]["is_current"] == 1

    # 2. Opposite boolean conflict (owned_by_user true vs false) -> keep_both MUST fail (409), keep_new archives old
    db.insert_statement(
        StatementRecord(
            id="own-yes",
            entity_id=None,
            statement_type="FACT",
            subject="Audient iD22",
            predicate="owned_by_user",
            object="true",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="own-no",
            entity_id=None,
            statement_type="FACT",
            subject="Audient iD22",
            predicate="owned_by_user",
            object="false",
            author="user",
            verification_status="DISPUTED",
            conflict_json=json.dumps({"has_conflict": True, "conflicting_id": "own-yes"}),
        )
    )
    q_bool = curator.get("/api/curation/review-queue?item_type=conflict").json()
    assert q_bool["items"][0]["conflict_context"]["allows_keep_both"] is False
    assert (
        curator.post(
            "/api/curation/review/resolve-conflict",
            json={"statement_id": "own-no", "conflicting_id": "own-yes", "choice": "keep_both"},
        ).status_code
        == 409
    )
    assert (
        curator.post(
            "/api/curation/review/resolve-conflict",
            json={"statement_id": "own-no", "conflicting_id": "own-yes", "choice": "keep_new"},
        ).status_code
        == 200
    )
    by_id = {r["id"]: r for r in db.get_statements()}
    assert by_id["own-no"]["verification_status"] == "USER_CONFIRMED" and by_id["own-no"]["is_current"] == 1
    assert by_id["own-yes"]["is_current"] == 0

    # 3. keep_existing & reject_both
    db.insert_statement(
        StatementRecord(id="a1", entity_id=None, statement_type="FACT", subject="App", predicate="uses", object="A", author="user", verification_status="USER_CONFIRMED")
    )
    db.insert_statement(
        StatementRecord(id="a2", entity_id=None, statement_type="FACT", subject="App", predicate="uses", object="B", author="user", verification_status="DISPUTED", conflict_json=json.dumps({"conflicting_id": "a1"}))
    )
    assert curator.post("/api/curation/review/resolve-conflict", json={"statement_id": "a2", "conflicting_id": "a1", "choice": "keep_existing"}).status_code == 200
    by_id = {r["id"]: r for r in db.get_statements()}
    assert by_id["a1"]["verification_status"] == "USER_CONFIRMED"
    assert by_id["a2"]["verification_status"] == "REJECTED"

    db.insert_statement(
        StatementRecord(id="b1", entity_id=None, statement_type="FACT", subject="Noise", predicate="uses", object="X", author="user", verification_status="PENDING")
    )
    db.insert_statement(
        StatementRecord(id="b2", entity_id=None, statement_type="FACT", subject="Noise", predicate="uses", object="Y", author="user", verification_status="DISPUTED", conflict_json=json.dumps({"conflicting_id": "b1"}))
    )
    assert curator.post("/api/curation/review/resolve-conflict", json={"statement_id": "b2", "conflicting_id": "b1", "choice": "reject_both"}).status_code == 200
    by_id = {r["id"]: r for r in db.get_statements()}
    assert by_id["b1"]["verification_status"] == "REJECTED"
    assert by_id["b2"]["verification_status"] == "REJECTED"
