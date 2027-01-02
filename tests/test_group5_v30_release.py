"""Release readiness & breaking cleanup tests for Group 5 (v3.0.0: #78, #79, #56)."""

import subprocess
import sys
from pathlib import Path

from engramvault.config import UI_VERSION
from engramvault.db.engine import Database
from engramvault.db.models import RelationRecord
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp.schemas import CANONICAL_TOOL_NAMES, MCP_TOOLS_SCHEMA
from engramvault.mcp_server import handle_mcp_jsonrpc
from engramvault.seed.seed_data import seed_database


def test_v30_mcp_schema_clean_and_unicode_arrows(tmp_path):
    assert len(MCP_TOOLS_SCHEMA) == 11
    assert {t["name"] for t in MCP_TOOLS_SCHEMA} == set(CANONICAL_TOOL_NAMES)
    assert all(t["name"].startswith("engramvault_") for t in MCP_TOOLS_SCHEMA)

    db = Database(tmp_path / "mcp.db")
    e1 = db.upsert_entity("EngramVault", "project")
    e2 = db.upsert_entity("Docker", "homelab_infra")
    db.insert_relation(
        RelationRecord(id="r-uni", from_entity_id=e1, to_entity_id=e2, relation_type="runs_on"),
        verification_status="USER_CONFIRMED",
    )
    planner = QueryPlanner(db)
    resp = handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "engramvault_get_entity_graph", "arguments": {"entity": "EngramVault", "depth": 1}},
        },
        db=db,
        planner=planner,
    )
    md = resp["result"]["content"][0]["text"]
    assert "→" in md
    assert "\\rightarrow" not in md
    assert "\\xrightarrow" not in md


def test_v30_drops_legacy_relations_table_and_dead_theme_css(tmp_path):
    db = Database(tmp_path / "fresh_v3.db")
    with db.get_connection() as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='relations'").fetchone() is None

    # Dead unreferenced theme CSS files are deleted (#79)
    themes_dir = Path("engramvault/web/static/css/themes")
    assert sorted(p.name for p in themes_dir.glob("*.css")) == ["themes.css"]

    # Cache-busting query strings on static JS/CSS and updated Service Worker version
    sw = Path("engramvault/web/static/service-worker.js").read_text(encoding="utf-8")
    assert "v2.15.2" not in sw
    assert f"engramvault-shell-v{UI_VERSION}" in sw

    index_html = Path("engramvault/web/templates/index.html").read_text(encoding="utf-8")
    assert "/static/js/core_query.js?v={{ ui_version }}" in index_html
    assert "/static/css/tailwind.css?v={{ ui_version }}" in index_html
    assert "Engram AI" not in index_html


def test_v30_seed_data_populates_blocks_and_graph_relations(tmp_path):
    db = Database(tmp_path / "demo.db")
    count = seed_database(db, trusted_source=True)
    assert count == 6
    blocks = db.list_memory_blocks(include_inactive=False)
    assert len(blocks) >= 2
    stats = db.get_stats()
    assert stats["relations"] >= 3
    assert stats["decisions"] >= 1


def test_v30_eval_retrieval_runs_out_of_the_box():
    proc = subprocess.run(
        [sys.executable, "scripts/eval_retrieval.py", "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"total_queries": 9' in proc.stdout


def test_v30_docs_and_placeholders_hygiene():
    for path in (
        "engramvault/web/templates/partials/modals.html",
        "engramvault/i18n/locales/en.json",
        "engramvault/i18n/locales/it.json",
        "engramvault/mcp/schemas.py",
    ):
        txt = Path(path).read_text(encoding="utf-8")
        assert "Yaesu" not in txt
        assert "TDK SA-X" not in txt
        assert "Audient iD22" not in txt

    arch = Path("ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "memory_blocks" in arch
    assert "drop_legacy_relations_table" in arch
    assert "Groq" not in arch

    sec = Path("SECURITY.md").read_text(encoding="utf-8")
    assert "3.0.x" in sec
    assert ".engramvault.key" in sec
