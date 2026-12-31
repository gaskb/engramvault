"""Tests for Issues #14, #15, #16, and #17 (SQL/FTS5 pre-filtering, Head+Tail enricher, VACUUM INTO backup, Entity Merge)."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.enricher import (
    KnowledgeEnricher,
    build_enrichment_dialogue_window,
    resolve_source_message_id,
)
from engramvault.search.embeddings import EmbeddingEngine
from legacy_app_fixture import create_legacy_app as create_app


@pytest.fixture(autouse=True)
def decoupled_env(monkeypatch):
    """Ensure complete independence from local .env secrets or external LLM APIs."""
    monkeypatch.setenv("ENGRAMVAULT_EMBEDDING_BACKEND", "native")
    monkeypatch.setenv("ENGRAMVAULT_JEV_ENABLED", "false")
    monkeypatch.delenv("ENGRAMVAULT_API_TOKEN", raising=False)
    monkeypatch.delenv("MEMORIA_API_TOKEN", raising=False)
    monkeypatch.delenv("ENGRAMVAULT_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("MEMORIA_WEB_PASSWORD", raising=False)


# --- Issue #14: SQL & FTS5 Pre-filtering in Contradiction and Semantic Dedup ---


def test_issue_14_dedup_beyond_500_records_with_bounded_embedding_calls(tmp_path: Path, monkeypatch):
    """Issue #14: find_duplicate_statement finds matches beyond 500 rows while calling embed_text <= 35 times."""
    db = Database(tmp_path / "large_dedup.db")

    # Insert 550 unrelated active FACT statements so target is beyond index 500
    ent_id = db.upsert_entity("GenericNode", "homelab_infra")
    with db.get_connection() as conn:
        for i in range(550):
            conn.execute(
                "INSERT INTO statements (id, entity_id, statement_type, subject, predicate, object, author, confidence, valid_from, is_current) "
                "VALUES (?, ?, 'FACT', ?, 'configured_with', ?, 'user', 1.0, ?, 1)",
                (f"stmt-bulk-{i}", ent_id, f"UnrelatedService_{i}", f" option_val_{i}", "2026-01-01T00:00:00Z"),
            )
        # Insert target statement with older valid_from so it sits at the very end (>500th row)
        conn.execute(
            "INSERT INTO statements (id, entity_id, statement_type, subject, predicate, object, author, confidence, valid_from, is_current) "
            "VALUES ('stmt-target-old', ?, 'FACT', 'Cluster Proxmox Homelab', 'configured_with', 'Storage ZFS RAIDZ1 ridondato', 'user', 1.0, '2020-01-01T00:00:00Z', 1)",
            (ent_id,),
        )
        conn.commit()

    embedder = EmbeddingEngine(backend="native")
    call_count = 0
    orig_embed = embedder.embed_text

    def counting_embed(text: str):
        nonlocal call_count
        call_count += 1
        return orig_embed(text)

    monkeypatch.setattr(embedder, "embed_text", counting_embed)

    dup = find_duplicate_statement(
        db=db,
        subject="Cluster Proxmox Homelab",
        predicate="configured_with",
        object_value="Storage ZFS RAIDZ1 ridondato",
        statement_type="FACT",
        embedder=embedder,
    )
    assert dup["is_duplicate"] is True
    assert dup["existing_id"] == "stmt-target-old"
    assert call_count <= 35, f"Expected bounded embedding calls (<=35), got {call_count}"

    # Also test semantic match via FTS5 pre-filter beyond 500th row
    call_count = 0
    dup_sem = find_duplicate_statement(
        db=db,
        subject="Cluster Proxmox Homelab",
        predicate="configured_with",
        object_value="Storage ZFS RAIDZ1 ridondato su server",
        statement_type="FACT",
        threshold=0.75,
        embedder=embedder,
    )
    assert dup_sem["is_duplicate"] is True
    assert dup_sem["existing_id"] == "stmt-target-old"
    assert call_count <= 35, f"Expected <=35 embedding calls on FTS pre-filtered candidates, got {call_count}"


def test_issue_14_indexed_contradiction_detection(tmp_path: Path):
    """Issue #14: detect_contradiction accurately detects FACT and DECISION conflicts via indexed SQL lookup."""
    db = Database(tmp_path / "contra.db")
    e_id = db.upsert_entity("Audient iD22", "audio_interface")
    db.insert_statement(
        StatementRecord(
            id="f-1",
            entity_id=e_id,
            statement_type="FACT",
            subject="Audient iD22",
            predicate="owned_by_user",
            object="true",
            author="user",
            is_current=1,
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="dec-1",
            topic="Database Vector Engine",
            decision_text="Abbandonato Qdrant per ridurre consumo RAM",
            status="ABANDONED",
            decided_at="2026-10-01T10:00:00Z",
        )
    )

    rep1 = detect_contradiction(db, "Audient iD22", "owned_by_user", "false", statement_type="FACT")
    assert rep1["has_conflict"] is True
    assert rep1["conflict_type"] == "CONTRADICTION"
    assert rep1["conflicting_id"] == "f-1"

    rep2 = detect_contradiction(db, "Database Vector Engine", "adopted", "true", statement_type="FACT")
    assert rep2["has_conflict"] is True
    assert rep2["conflicting_id"] == "dec-1"


# --- Issue #15: Head+Tail Context Windowing and Source Message Linking in Enricher ---


def test_issue_15_head_tail_windowing_and_source_message_linking(tmp_path: Path, monkeypatch):
    """Issue #15: Long conversations include both Head and Tail in LLM prompt and link facts/decisions to specific messages."""
    db = Database(tmp_path / "enrich_ht.db")

    # Build a long conversation (>12,000 chars) where the final architectural decision is at the very end
    messages = [
        {
            "id": "msg-0-intro",
            "role": "user",
            "content": "Stiamo progettando il sistema di backup per il cluster Proxmox VE in homelab.",
            "ts": "2026-10-01T10:00:00Z",
        },
        {
            "id": "msg-1-huge-log",
            "role": "assistant",
            "content": "Ecco i log di test:\n```text\n" + ("LINEA_LOG_DEBUG_VERBOSE_1234567890\n" * 350) + "```",
            "ts": "2026-10-01T10:01:00Z",
        },
        {
            "id": "msg-2-middle",
            "role": "user",
            "content": "Discussione intermedia generica " + ("dettaglio " * 400),
            "ts": "2026-10-01T10:02:00Z",
        },
        {
            "id": "msg-3-final-decision",
            "role": "user",
            "content": "Conclusione definitiva: abbiamo deciso di adottare BorgBackup con repository cifrato su NAS Synology DS920+.",
            "ts": "2026-10-01T10:15:00Z",
        },
    ]

    window_text = build_enrichment_dialogue_window(messages, max_chars=6000)
    assert len(window_text) <= 6200
    assert "Stiamo progettando il sistema di backup" in window_text  # Head preserved
    assert "BorgBackup con repository cifrato su NAS Synology DS920+" in window_text  # Tail preserved!

    # Test message-level source linking
    matched_msg_id = resolve_source_message_id(
        messages, "Synology DS920+", "BorgBackup con repository cifrato", role_hint="user"
    )
    assert matched_msg_id == "msg-3-final-decision"

    # End-to-end test in KnowledgeEnricher with mocked LLM
    from engramvault.adapters.base import NormalizedConversation, NormalizedMessage

    conv = NormalizedConversation(
        assistant="claude_code",
        title="Architettura Backup Homelab",
        date="2026-10-01T10:00:00Z",
        external_ref="cc-long-1",
        messages=[NormalizedMessage(role=m["role"], text=m["content"], ts=m["ts"]) for m in messages],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [(0, "chunk", None)])

    class DummyLLM:
        model = "mock-llm"
        provider_name = "mock"

        def is_configured(self):
            return True

        def chat_completion(self, messages, system_prompt="", temperature=0.1, max_tokens=1500):
            prompt_body = messages[0]["content"]
            assert "BorgBackup" in prompt_body  # Must not be truncated out!
            return (
                '{"entities": [{"name": "Synology DS920+", "category": "homelab_infra"}], '
                '"facts": [{"subject": "Synology DS920+", "predicate": "owned_by_user", "object": "true", "notes": "NAS backup"}], '
                '"claims": [], '
                '"decisions": [{"topic": "Sistema Backup", "decision": "Adottare BorgBackup su NAS Synology DS920+", "status": "ADOPTED"}], '
                '"relations": []}'
            )

    enricher = KnowledgeEnricher(db, llm=DummyLLM())
    res = enricher.run_batch()
    assert res["processed"] == 1
    assert res["new_facts"] == 1
    assert res["new_decisions"] == 1

    saved_conv = db.get_conversation(conv_id)
    last_msg_id = saved_conv["messages"][-1]["id"]

    facts = db.get_statements(statement_type="FACT")
    assert facts[0]["source_message_id"] == last_msg_id
    decs = db.get_decisions()
    assert decs[0]["source_message_id"] == last_msg_id


# --- Issue #16: Atomic Online SQLite Backup (VACUUM INTO) & Retention ---


def test_issue_16_atomic_sqlite_backup_and_retention(tmp_path: Path):
    """Issue #16: Database.backup_to creates a valid SQLite copy via VACUUM INTO and rotates old backups."""
    db = Database(tmp_path / "prod_vault.db")
    db.upsert_entity("Nakamichi CR-3", "hardware_deck")

    backup_dir = tmp_path / "backups"
    created_paths = []
    for i in range(4):
        target = backup_dir / f"vault-backup-2026100{i}-120000.db"
        info = db.backup_to(target_path=target, backup_dir=backup_dir, keep=2)
        assert info["status"] == "success"
        assert info["size_bytes"] > 0
        created_paths.append(target)

    # Retention keep=2 should leave only the 2 newest backups
    backups = db.list_backups(backup_dir=backup_dir)
    assert len(backups) == 2

    # Verify SQLite integrity and contents of the latest backup
    latest_path = Path(backups[0]["path"])
    assert latest_path.exists()
    with sqlite3.connect(str(latest_path)) as bconn:
        integrity = bconn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"
        ent_name = bconn.execute("SELECT name FROM entities WHERE normalized_name = 'nakamichi cr-3'").fetchone()[0]
        assert ent_name == "Nakamichi CR-3"


def test_issue_16_backup_api_auth_protection(tmp_path: Path):
    """Issue #16: Error path — /api/admin/backup rejects unauthorized requests when security is active."""
    db_path = tmp_path / "sec_backup.db"
    app = create_app(db_path)
    app.state.security_mgr.update_config(api_token_required=True, custom_api_token="secret-admin-token")
    client = TestClient(app)

    # Unauthorized call -> 401
    r_unauth = client.post("/api/admin/backup", json={"keep": 3})
    assert r_unauth.status_code == 401

    # Authorized call -> 200
    r_auth = client.post(
        "/api/admin/backup",
        json={"keep": 3},
        headers={"Authorization": "Bearer secret-admin-token"},
    )
    assert r_auth.status_code == 200
    assert r_auth.json()["status"] == "success"

    r_list = client.get(
        "/api/admin/backups",
        headers={"Authorization": "Bearer secret-admin-token"},
    )
    assert r_list.status_code == 200
    assert len(r_list.json()["backups"]) == 1


# --- Issue #17: Entity Alias Resolution & Atomic Entity Merge in Knowledge Graph ---


def test_issue_17_atomic_entity_merge_and_graph_preservation(tmp_path: Path):
    """Issue #17: merge_entities reassigns statements and relations, prevents self-loops/duplicates, and deletes source."""
    db = Database(tmp_path / "merge_graph.db")

    id_source = db.upsert_entity("PVE", "general")
    id_target = db.upsert_entity("Proxmox VE", "homelab_infra")
    id_other = db.upsert_entity("Intel N100", "hardware_pc")

    # Statements on both source and target
    db.insert_statement(
        StatementRecord(
            id="s-pve",
            entity_id=id_source,
            statement_type="FACT",
            subject="PVE",
            predicate="configured_with",
            object="ZFS Mirror",
            author="user",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="s-proxmox",
            entity_id=id_target,
            statement_type="FACT",
            subject="Proxmox VE",
            predicate="owned_by_user",
            object="true",
            author="user",
        )
    )

    # Relations:
    # 1. Duplicate relation on both source and target to Intel N100 (must not violate UNIQUE constraint)
    db.insert_relation(RelationRecord(id="r-1", from_entity_id=id_source, to_entity_id=id_other, relation_type="runs_on"))
    db.insert_relation(RelationRecord(id="r-2", from_entity_id=id_target, to_entity_id=id_other, relation_type="runs_on"))
    # 2. Unique relation on source only (must move to target)
    db.insert_relation(RelationRecord(id="r-3", from_entity_id=id_source, to_entity_id=id_other, relation_type="installed_on"))
    # 3. Direct relation between source and target (must be removed to prevent self-loop!)
    db.insert_relation(RelationRecord(id="r-loop", from_entity_id=id_source, to_entity_id=id_target, relation_type="part_of"))

    # Duplicate candidates detection should spot PVE / Proxmox VE or similar pairs
    db.upsert_entity("Proxmox", "homelab_infra")
    dups = db.find_duplicate_entities()
    assert any(
        {d["source"]["normalized_name"], d["target"]["normalized_name"]} == {"proxmox", "proxmox ve"}
        for d in dups
    )

    res = db.merge_entities(source_id=id_source, target_id=id_target)
    assert res["status"] == "success"
    assert res["statements_reassigned"] == 1

    # Verify source entity is deleted
    entities = db.get_entities()
    assert not any(e["id"] == id_source for e in entities)

    # Verify both scalar statements now belong to id_target and subject was canonicalized
    target_stmts = db.get_statements(entity_id=id_target)
    scalar_stmts = [s for s in target_stmts if s.get("object_entity_id") is None]
    assert len(scalar_stmts) == 2
    assert all(s["subject"] == "Proxmox VE" for s in target_stmts)

    # Verify relations: both 'runs_on' and 'installed_on' exist on id_target, and zero self-loops exist
    rels = db.get_relations(entity_id=id_target)
    rel_types = {r["relation_type"] for r in rels}
    assert rel_types == {"runs_on", "installed_on"}
    assert all(r["from_entity_id"] != r["to_entity_id"] for r in rels)


def test_issue_17_entity_merge_api_and_error_paths(tmp_path: Path):
    """Issue #17: Error paths — merging same entity or missing entity returns 400/404 via API."""
    db_path = tmp_path / "merge_api.db"
    app = create_app(db_path)
    client = TestClient(app)

    e1 = app.state.db.upsert_entity("Audient iD22", "audio_interface")
    e2 = app.state.db.upsert_entity("iD22", "general")

    # Error path 1: source_id == target_id -> 400
    r_same = client.post("/api/curation/entities/merge", json={"source_id": e1, "target_id": e1})
    assert r_same.status_code == 400

    # Error path 2: non-existent entity -> 404
    r_missing = client.post("/api/curation/entities/merge", json={"source_id": "non-existent", "target_id": e1})
    assert r_missing.status_code == 404

    # Happy path: merge e2 into e1 -> 200
    r_ok = client.post("/api/curation/entities/merge", json={"source_id": e2, "target_id": e1})
    assert r_ok.status_code == 200
    assert r_ok.json()["target_id"] == e1
