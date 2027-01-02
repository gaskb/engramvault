"""Tests for semantic deduplication of FACT, CLAIM, and DECISION (Issue #11)."""

from fastapi.testclient import TestClient

from engramvault.db.engine import Database, utc_now_iso
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.knowledge.dedup import (
    find_duplicate_decision,
    find_duplicate_statement,
)
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp_server import handle_mcp_jsonrpc
from engramvault.search.embeddings import EmbeddingEngine
from legacy_app_fixture import create_legacy_app as create_app


def _make_db(tmp_path):
    return Database(tmp_path / "dedup_test.db")


def test_exact_duplicate_statement_and_decision(tmp_path):
    db = _make_db(tmp_path)
    ent_id = db.upsert_entity("Proxmox", "homelab_infra")
    db.insert_statement(
        StatementRecord(
            id="fact-1",
            entity_id=ent_id,
            statement_type="FACT",
            subject="Proxmox",
            predicate="runs_on",
            object="Intel N100",
            author="user",
            valid_from=utc_now_iso(),
            is_current=1,
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="dec-1",
            topic="Primary Database",
            decision_text="Use SQLite with WAL and FTS5",
            status="ADOPTED",
            decided_at=utc_now_iso(),
        )
    )

    dup_stmt = find_duplicate_statement(db, "  proxmox ", "RUNS_ON", "intel n100", statement_type="FACT")
    assert dup_stmt["is_duplicate"] is True
    assert dup_stmt["existing_id"] == "fact-1"
    assert dup_stmt["match_type"] == "exact"
    assert dup_stmt["similarity"] == 1.0

    dup_dec = find_duplicate_decision(db, "primary database", "use sqlite with wal and fts5", status="ADOPTED")
    assert dup_dec["is_duplicate"] is True
    assert dup_dec["existing_id"] == "dec-1"
    assert dup_dec["match_type"] == "exact"


def test_semantic_paraphrase_deduplication(tmp_path):
    db = _make_db(tmp_path)
    ent_id = db.upsert_entity("Homelab Server", "homelab_infra")
    db.insert_statement(
        StatementRecord(
            id="fact-sem-1",
            entity_id=ent_id,
            statement_type="FACT",
            subject="Homelab Server",
            predicate="configured_with",
            object="Proxmox VE hypervisor and Docker containers",
            author="user",
            valid_from=utc_now_iso(),
            is_current=1,
        )
    )

    embedder = EmbeddingEngine(backend_mode="native")
    dup = find_duplicate_statement(
        db,
        subject="Homelab Server",
        predicate="configured_with",
        object_value="Proxmox VE hypervisor with Docker containers",
        statement_type="FACT",
        threshold=0.75,
        embedder=embedder,
    )
    assert dup["is_duplicate"] is True
    assert dup["existing_id"] == "fact-sem-1"
    assert dup["match_type"] == "semantic"
    assert dup["similarity"] >= 0.75


def test_same_subject_predicate_different_state_is_not_duplicate(tmp_path):
    db = _make_db(tmp_path)
    ent_id = db.upsert_entity("Audio Deck", "audio")
    db.insert_statement(
        StatementRecord(
            id="fact-state-1",
            entity_id=ent_id,
            statement_type="FACT",
            subject="Audio Deck",
            predicate="status",
            object="operativo",
            author="user",
            valid_from=utc_now_iso(),
            is_current=1,
        )
    )
    dup = find_duplicate_statement(db, "Audio Deck", "status", "dismesso", statement_type="FACT")
    assert dup["is_duplicate"] is False


def test_alphanumeric_identifier_guard_prevents_false_positive(tmp_path):
    db = _make_db(tmp_path)
    ent_id = db.upsert_entity("Mini PC", "hardware_pc")
    db.insert_statement(
        StatementRecord(
            id="fact-n100",
            entity_id=ent_id,
            statement_type="FACT",
            subject="Mini PC",
            predicate="cpu_model",
            object="Intel N100",
            author="user",
            valid_from=utc_now_iso(),
            is_current=1,
        )
    )

    embedder = EmbeddingEngine(backend_mode="native")
    dup = find_duplicate_statement(
        db,
        subject="Mini PC",
        predicate="cpu_model",
        object_value="Intel N200",
        statement_type="FACT",
        threshold=0.50,
        embedder=embedder,
    )
    assert dup["is_duplicate"] is False
    assert dup["existing_id"] is None


def test_threshold_zero_disables_dedup(tmp_path):
    db = _make_db(tmp_path)
    ent_id = db.upsert_entity("EngramVault", "software")
    db.insert_statement(
        StatementRecord(
            id="fact-off",
            entity_id=ent_id,
            statement_type="FACT",
            subject="EngramVault",
            predicate="port",
            object="5006",
            author="user",
            valid_from=utc_now_iso(),
            is_current=1,
        )
    )
    dup = find_duplicate_statement(db, "EngramVault", "port", "5006", threshold=0.0)
    assert dup["is_duplicate"] is False


def test_empty_inputs_and_empty_db_edge_cases(tmp_path):
    db = _make_db(tmp_path)
    assert find_duplicate_statement(db, "", "runs_on", "Docker")["is_duplicate"] is False
    assert find_duplicate_statement(db, "EngramVault", "runs_on", "")["is_duplicate"] is False
    assert find_duplicate_decision(db, "", "Use SQLite")["is_duplicate"] is False
    assert find_duplicate_decision(db, "DB", "")["is_duplicate"] is False


def test_agent_remember_api_and_mcp_deduplication(tmp_path, monkeypatch):
    monkeypatch.setattr("engramvault.web.app.WATCH_ENABLED", False)
    db_path = tmp_path / "api_dedup.db"
    app = create_app(db_path=db_path)
    client = TestClient(app)

    payload = {
        "record_type": "fact",
        "subject": "Traefik",
        "predicate": "runs_on",
        "object_value": "Docker Homelab",
        "category": "homelab_infra",
    }
    r1 = client.post("/api/v1/agent/remember", json=payload)
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["dedup_status"] == "created"
    assert d1["deduplicated"] is False

    r2 = client.post("/api/v1/agent/remember", json=payload)
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["dedup_status"] == "deduplicated"
    assert d2["deduplicated"] is True
    assert d2["id"] == d1["id"]

    db = Database(db_path)
    planner = QueryPlanner(db)
    mcp_req1 = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "engramvault_remember_decision",
            "arguments": {
                "topic": "Reverse Proxy",
                "decision_text": "Use Traefik for homelab services",
                "status": "ADOPTED",
            },
        },
    }
    res1 = handle_mcp_jsonrpc(mcp_req1, db=db, planner=planner)
    assert "Decisione registrata" in res1["result"]["content"][0]["text"]

    res2 = handle_mcp_jsonrpc(mcp_req1, db=db, planner=planner)
    assert "deduplicata" in res2["result"]["content"][0]["text"]
    assert res2["result"]["structuredContent"]["deduplicated"] is True
