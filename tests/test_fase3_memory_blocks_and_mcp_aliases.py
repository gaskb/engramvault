"""Tests for Fase 3: Core Memory Blocks (#37) and canonical engramvault_* MCP tools (#66)."""

import logging
from pathlib import Path

from fastapi.testclient import TestClient

from engramvault.db.engine import Database
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp.schemas import CANONICAL_TOOL_NAMES, LEGACY_TO_CANONICAL_TOOL, MCP_TOOLS_SCHEMA
from engramvault.mcp_server import handle_mcp_jsonrpc, tool_scope
from engramvault.security.credentials import CURATE, READ, WRITE
from legacy_app_fixture import ADMIN_HEADERS, create_legacy_app as create_app


# --- Issue #37: Core Memory Blocks CRUD, budget, /context, and MCP ---


def test_memory_blocks_crud_budget_and_context_filtering(tmp_path: Path):
    db_path = tmp_path / "blocks.db"
    app = create_app(db_path)
    client = TestClient(app, headers=ADMIN_HEADERS)

    # 1. Create global block + domain-specific block
    r_glob = client.post(
        "/api/memory-blocks",
        json={
            "label": "coding_standards",
            "title": "Coding Standards",
            "content": "Always use FastAPI and SQLite WAL.",
            "max_chars": 120,
            "category": None,
        },
    )
    assert r_glob.status_code == 201
    b_glob = r_glob.json()
    assert b_glob["used_chars"] == len("Always use FastAPI and SQLite WAL.")
    assert b_glob["remaining_chars"] == 120 - b_glob["used_chars"]

    r_dom = client.post(
        "/api/memory-blocks",
        json={
            "label": "homelab_topology",
            "title": "Homelab Topology",
            "content": "VM 103 web-server at 192.168.1.220",
            "max_chars": 200,
            "category": "homelab_infra",
        },
    )
    assert r_dom.status_code == 201

    # Duplicate label -> 409
    r_dup = client.post(
        "/api/memory-blocks",
        json={"label": "coding_standards", "title": "Dup", "content": "x", "max_chars": 200},
    )
    assert r_dup.status_code == 409

    # 2. Budget enforcement on replace & append -> 422
    r_over_replace = client.patch(
        "/api/memory-blocks/coding_standards",
        json={"content": "x" * 121, "operation": "replace"},
    )
    assert r_over_replace.status_code == 422
    assert r_over_replace.json()["detail"]["max_chars"] == 120

    r_over_append = client.patch(
        "/api/memory-blocks/coding_standards",
        json={"content": "y" * 100, "operation": "append"},
    )
    assert r_over_append.status_code == 422

    # Valid append fits budget (accounting for '\n')
    r_ok_append = client.patch(
        "/api/memory-blocks/coding_standards",
        json={"content": "Zero co-authors.", "operation": "append"},
    )
    assert r_ok_append.status_code == 200
    assert "Zero co-authors." in r_ok_append.json()["content"]

    # 3. /context filtering:
    # - categories="software" -> includes global block ('coding_standards') but NOT 'homelab_topology'
    r_ctx_sw = client.get("/api/v1/agent/context", params={"categories": "software"})
    assert r_ctx_sw.status_code == 200
    labels_sw = {b["label"] for b in r_ctx_sw.json()["memory_blocks"]}
    assert labels_sw == {"coding_standards"}
    assert "## 🧠 Core Memory Blocks" in r_ctx_sw.json()["context_markdown"]

    # - categories="homelab_infra" -> includes both 'homelab_topology' and global 'coding_standards'
    r_ctx_hl = client.get("/api/v1/agent/context", params={"categories": "homelab_infra"})
    labels_hl = {b["label"] for b in r_ctx_hl.json()["memory_blocks"]}
    assert labels_hl == {"coding_standards", "homelab_topology"}

    # - explicit blocks="homelab_topology" -> ONLY that block
    r_ctx_explicit = client.get("/api/v1/agent/context", params={"blocks": "homelab_topology"})
    labels_ex = {b["label"] for b in r_ctx_explicit.json()["memory_blocks"]}
    assert labels_ex == {"homelab_topology"}

    # 4. Disable & delete
    r_dis = client.patch("/api/memory-blocks/homelab_topology", json={"is_active": False})
    assert r_dis.status_code == 200
    assert r_dis.json()["is_active"] is False
    assert client.get("/api/memory-blocks").json() == [r_ok_append.json()]
    assert len(client.get("/api/memory-blocks?include_inactive=true").json()) == 2

    r_del = client.delete("/api/memory-blocks/homelab_topology")
    assert r_del.status_code == 200
    assert client.get("/api/memory-blocks/homelab_topology").status_code == 404


def test_mcp_block_tools_and_engramvault_canonical_aliases(tmp_path: Path, caplog):
    db = Database(tmp_path / "mcp_blocks.db")
    db.create_memory_block(
        label="core_profile",
        title="Core Profile",
        content="Developer self-hosting EngramVault.",
        max_chars=150,
    )
    planner = QueryPlanner(db)

    # 1. Verify tools/list exposes both canonical engramvault_* and deprecated memoria_* aliases
    tools_resp = handle_mcp_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        db=db,
        planner=planner,
    )
    tool_map = {t["name"]: t for t in tools_resp["result"]["tools"]}
    for cname in CANONICAL_TOOL_NAMES:
        assert cname in tool_map
    for legacy, canonical in LEGACY_TO_CANONICAL_TOOL.items():
        assert legacy in tool_map
        assert "[DEPRECATED:" in tool_map[legacy]["description"]
        assert canonical in tool_map[legacy]["description"]
        assert tool_scope(legacy) == tool_scope(canonical)

    assert tool_scope("engramvault_get_blocks") == READ
    assert tool_scope("engramvault_update_block") == CURATE
    assert tool_scope("engramvault_forget_fact") == CURATE

    # 2. Canonical engramvault_get_blocks & engramvault_update_block
    r_get = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "engramvault_get_blocks", "arguments": {"label": "core_profile"}},
        },
        db=db,
        planner=planner,
    )
    assert r_get["result"].get("isError") is not True
    assert r_get["result"]["structuredContent"]["label"] == "core_profile"

    r_upd = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "engramvault_update_block",
                "arguments": {"label": "core_profile", "content": "Uses SQLite WAL.", "operation": "append"},
            },
        },
        db=db,
        planner=planner,
    )
    assert r_upd["result"].get("isError") is not True
    assert "Uses SQLite WAL." in r_upd["result"]["structuredContent"]["content"]

    # Budget overflow via MCP returns structured error
    r_over = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "engramvault_update_block",
                "arguments": {"label": "core_profile", "content": "z" * 200, "operation": "replace"},
            },
        },
        db=db,
        planner=planner,
    )
    assert r_over["result"]["isError"] is True
    assert r_over["result"]["structuredContent"]["error"] == "budget_exceeded"

    # 3. Calling legacy memoria_get_context emits deprecation warning and returns identical result
    with caplog.at_level(logging.WARNING, logger="engramvault.mcp.handlers"):
        r_leg = handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "memoria_get_context", "arguments": {}},
            },
            db=db,
            planner=planner,
        )
    r_can = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "engramvault_get_context", "arguments": {}},
        },
        db=db,
        planner=planner,
    )
    assert r_leg["result"]["structuredContent"]["blocks_count"] == 1
    assert r_can["result"]["structuredContent"]["blocks_count"] == 1
    assert any("Deprecated MCP tool 'memoria_get_context'" in rec.message for rec in caplog.records)
