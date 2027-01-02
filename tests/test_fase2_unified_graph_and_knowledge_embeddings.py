"""Tests for Fase 2: unified relations in statements (#36) and Knowledge Layer embeddings (#64)."""

import sqlite3
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from engramvault.db.engine import Database
from engramvault.db.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS, run_migrations
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.embedding_space import EMBEDDING_DIM
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp_server import handle_mcp_jsonrpc
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.reindex import reindex_database_embeddings, reindex_knowledge_layer
from legacy_app_fixture import create_legacy_app as create_app


# --- Issue #36: Unified relations in statements + forget_fact ---


def test_m005_migrates_legacy_relations_as_pending_statements(tmp_path: Path):
    db_path = tmp_path / "legacy_v4.db"
    schema_sql = (Path(__file__).resolve().parent.parent / "engramvault" / "db" / "schema.sql").read_text(
        encoding="utf-8"
    )
    conn = sqlite3.connect(db_path)
    conn.executescript(schema_sql)
    # Run migrations only up to v4 and recreate the legacy v4 relations table
    run_migrations(conn, migrations=[m for m in MIGRATIONS if m.version <= 4])
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS relations (
            id TEXT PRIMARY KEY,
            from_entity_id TEXT NOT NULL,
            to_entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            source_message_id TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO entities(id, name, category, normalized_name, created_at) VALUES ('e1', 'EngramVault', 'project', 'engramvault', '2026-10-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO entities(id, name, category, normalized_name, created_at) VALUES ('e2', 'SQLite', 'software', 'sqlite', '2026-10-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO relations(id, from_entity_id, to_entity_id, relation_type) VALUES ('r1', 'e1', 'e2', 'uses')"
    )
    conn.commit()
    conn.close()

    # Opening Database runs v5..v10 (migrating relations into statements, then dropping legacy relations table)
    db = Database(db_path)
    with db.get_connection() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
        assert c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='relations'").fetchone() is None
        migrated = c.execute("SELECT * FROM statements WHERE id = 'r1'").fetchone()
        assert migrated is not None
        assert migrated["entity_id"] == "e1"
        assert migrated["object_entity_id"] == "e2"
        assert migrated["predicate"] == "uses"
        assert migrated["verification_status"] == "PENDING"
        assert migrated["is_current"] == 1


def test_statement_auto_links_object_entity_and_supports_multihop_and_forget(tmp_path: Path):
    db = Database(tmp_path / "unified_graph.db")
    e_mic = db.upsert_entity("Shure SM58", "audio_pro_studio")
    e_iface = db.upsert_entity("Audient iD24", "audio_interface")
    e_mac = db.upsert_entity("Mac Mini M2", "hardware_pc")

    # Insert as regular FACT statements — object matches existing entity name -> auto object_entity_id
    sid1 = db.insert_statement(
        StatementRecord(
            id=str(uuid.uuid4()),
            entity_id=e_mic,
            statement_type="FACT",
            subject="Shure SM58",
            predicate="connected_to",
            object="Audient iD24",
            author="user",
            notes="Studio desk wiring",
        )
    )
    db.insert_statement(
        StatementRecord(
            id=str(uuid.uuid4()),
            entity_id=e_iface,
            statement_type="FACT",
            subject="Audient iD24",
            predicate="connected_to",
            object="Mac Mini M2",
            author="user",
        )
    )

    graph_2hop = db.get_entity_graph("Shure SM58", depth=2)
    assert len(graph_2hop["nodes"]) == 3
    assert len(graph_2hop["edges"]) == 2

    # Forget edge via MCP engramvault_forget_fact
    planner = QueryPlanner(db)
    forget_resp = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "engramvault_forget_fact",
                "arguments": {
                    "subject": "Shure SM58",
                    "predicate": "connected_to",
                    "reason": "Spostato su Zen Go",
                },
            },
        },
        db=db,
        planner=planner,
    )
    assert forget_resp["result"].get("isError") is not True
    assert forget_resp["result"]["structuredContent"]["status"] == "forgotten"

    # Active graph no longer includes forgotten edge; historical graph still shows it
    graph_after = db.get_entity_graph("Shure SM58", depth=2)
    assert len(graph_after["edges"]) == 0
    graph_hist = db.get_entity_graph("Shure SM58", depth=2, include_historical=True)
    assert len(graph_hist["edges"]) == 2

    # Verify original note was preserved and reason appended
    with db.get_connection() as conn:
        row = conn.execute("SELECT is_current, valid_until, notes FROM statements WHERE id = ?", (sid1,)).fetchone()
    assert row["is_current"] == 0
    assert row["valid_until"] is not None
    assert "Studio desk wiring" in row["notes"]
    assert "Spostato su Zen Go" in row["notes"]


def test_forget_rest_endpoint_disambiguates_multiple_matches(tmp_path: Path):
    db_path = tmp_path / "forget_rest.db"
    db = Database(db_path)
    e_ev = db.upsert_entity("EngramVault", "project")
    db.insert_statement(
        StatementRecord(
            id="s-sql", entity_id=e_ev, statement_type="FACT",
            subject="EngramVault", predicate="uses", object="SQLite", author="user",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="s-mcp", entity_id=e_ev, statement_type="FACT",
            subject="EngramVault", predicate="uses", object="MCP", author="user",
        )
    )

    app = create_app(db_path)
    curate_cred = app.state.security_mgr.credentials.create("curator-test", ["memory:curate"])
    curate_headers = {"Authorization": f"Bearer {curate_cred['token']}"}
    client = TestClient(app)

    # Ambiguous without object_value -> 409 with candidates, nothing modified
    r_amb = client.post(
        "/api/v1/agent/forget",
        json={"subject": "EngramVault", "predicate": "uses"},
        headers=curate_headers,
    )
    assert r_amb.status_code == 409
    assert r_amb.json()["status"] == "ambiguous"
    assert len(r_amb.json()["candidates"]) == 2

    # Disambiguated with object_value -> 200 forgotten
    r_ok = client.post(
        "/api/v1/agent/forget",
        json={"subject": "EngramVault", "predicate": "uses", "object_value": "MCP", "reason": "Test"},
        headers=curate_headers,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["id"] == "s-mcp"


def test_merge_entities_updates_object_entity_id_and_removes_self_loops(tmp_path: Path):
    db = Database(tmp_path / "merge_unified.db")
    e_a = db.upsert_entity("Proxmox", "homelab_infra")
    e_b = db.upsert_entity("Proxmox VE", "homelab_infra")
    e_vm = db.upsert_entity("VM 103", "homelab_infra")

    # Direct edge between source and target (should become self-loop and be removed)
    db.insert_relation(RelationRecord(id="r-loop", from_entity_id=e_a, to_entity_id=e_b, relation_type="alias_of"))
    # Incoming edge to source (should be reassigned to target)
    db.insert_relation(RelationRecord(id="r-in", from_entity_id=e_vm, to_entity_id=e_a, relation_type="runs_on"))

    res = db.merge_entities(e_a, e_b)
    assert res["self_loops_removed"] == 1
    assert res["relations_reassigned"] == 1

    rels = db.get_relations(entity_id=e_b)
    assert len(rels) == 1
    assert rels[0]["from_name"] == "VM 103"
    assert rels[0]["to_name"] == "Proxmox VE"


# --- Issue #64: Knowledge Layer embeddings, hybrid search & reindex ---


def test_write_time_embeddings_and_semantic_knowledge_search(tmp_path: Path):
    db = Database(tmp_path / "knowledge_vec.db")
    e_net = db.upsert_entity("NPM Gateway", "homelab_infra")
    db.insert_statement(
        StatementRecord(
            id="f-net",
            entity_id=e_net,
            statement_type="FACT",
            subject="NPM Gateway",
            predicate="configured_with",
            object="rete certificato tls vpn",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-net",
            topic="Sicurezza Rete",
            decision_text="Usare certificato ssl e vpn wireguard per accesso remoto",
            status="ADOPTED",
            author="user",
            verification_status="USER_CONFIRMED",
            decided_at="2026-12-30T10:00:00Z",
        )
    )

    with db.get_connection() as conn:
        s_row = conn.execute("SELECT length(embedding) AS sz, embedding_space_id FROM statements WHERE id='f-net'").fetchone()
        d_row = conn.execute("SELECT length(embedding) AS sz, embedding_space_id FROM decisions WHERE id='d-net'").fetchone()
    assert s_row["sz"] == EMBEDDING_DIM * 4
    assert s_row["embedding_space_id"] is not None
    assert d_row["sz"] == EMBEDDING_DIM * 4
    assert d_row["embedding_space_id"] is not None

    # Query in English with ZERO lexical overlap with "rete certificato" -> matched semantically via concept cluster!
    res = db.search_knowledge("network certificate proxy", limit=5)
    assert any(s["id"] == "f-net" for s in res["statements"])
    assert any(d["id"] == "d-net" for d in res["decisions"])


def test_reindex_backfills_missing_knowledge_embeddings(tmp_path: Path):
    db = Database(tmp_path / "reindex_kl.db")
    e1 = db.upsert_entity("EngramVault", "project")
    db.insert_statement(
        StatementRecord(
            id="s-null", entity_id=e1, statement_type="FACT",
            subject="EngramVault", predicate="uses", object="SQLite", author="user",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-null", topic="DB", decision_text="Usare SQLite WAL",
            status="ADOPTED", author="user", decided_at="2026-12-30T10:00:00Z",
        )
    )
    # Simulate legacy rows with NULL embeddings
    with db.get_connection() as conn:
        conn.execute("UPDATE statements SET embedding=NULL, embedding_space_id=NULL")
        conn.execute("UPDATE decisions SET embedding=NULL, embedding_space_id=NULL")
        conn.commit()

    eng = EmbeddingEngine(backend="native")
    kl_stats = reindex_knowledge_layer(db, eng)
    assert kl_stats["statements"] >= 1
    assert kl_stats["decisions"] >= 1

    # Also verify full reindex_database_embeddings reports knowledge counts
    full_stats = reindex_database_embeddings(db, eng)
    assert full_stats["status"] == "success"
    assert "reindexed_statements" in full_stats
    assert "reindexed_decisions" in full_stats
