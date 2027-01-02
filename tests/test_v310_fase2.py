"""Regression and feature tests for Fase 2 (v3.1.0): Issues #83, #84, and #85."""

import inspect
import json
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.cli.main import cmd_draft_block, cmd_restore
from engramvault.config import UI_VERSION
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp_server import handle_mcp_tool_call
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.hybrid import HybridSearcher
from engramvault.security.rate_limit import AuthRateLimiter
from engramvault.web.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Issue #83: Auth rate limiting, strict CSP, live-DB restore guard, Docker ops
# ---------------------------------------------------------------------------


def test_auth_rate_limit_login_and_bootstrap_returns_429_and_resets(tmp_path: Path):
    app = create_app(tmp_path / "ratelimit.db")
    app.state.security_mgr.update_config(web_password="correct-horse-battery")
    app.state.auth_rate_limiter = AuthRateLimiter(
        max_attempts=3, window_seconds=120, lockout_seconds=60
    )

    with TestClient(app) as client:
        for _ in range(3):
            res = client.post("/api/auth/login", json={"password": "wrong"})
            assert res.status_code == 401

        blocked = client.post("/api/auth/login", json={"password": "wrong"})
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1

        # Even the right password is blocked while locked out
        still_blocked = client.post("/api/auth/login", json={"password": "correct-horse-battery"})
        assert still_blocked.status_code == 429

        # Separate bootstrap scope also enforces 429 independently
        for _ in range(3):
            b_res = client.post(
                "/api/auth/bootstrap",
                json={"bootstrap_token": "bad-token", "password": "new-secure-password"},
            )
            assert b_res.status_code in (401, 403, 409)

        b_blocked = client.post(
            "/api/auth/bootstrap",
            json={"bootstrap_token": "bad-token", "password": "new-secure-password"},
        )
        assert b_blocked.status_code == 429
        assert int(b_blocked.headers["Retry-After"]) >= 1

    # Reset and verify a successful login clears prior failures
    app.state.auth_rate_limiter.reset()
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        assert client.post("/api/auth/login", json={"password": "correct-horse-battery"}).status_code == 200
        # Counter cleared: 2 more wrong attempts must not trigger 429 yet
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401


def test_strict_csp_header_and_ui_pwa_smoke(tmp_path: Path):
    app = create_app(tmp_path / "csp_ui.db")
    app.state.security_mgr.update_config(web_password="csp-test-password")

    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    inline_handler_re = re.compile(
        r"""\bon(?:click|submit|change|input|keydown|keyup|keypress|focus|blur|load|error)\s*=\s*["']""",
        re.IGNORECASE,
    )

    with TestClient(app) as client:
        # 1. Login page: strict CSP, zero inline scripts/handlers, login.js loads
        login_resp = client.get("/login")
        assert login_resp.status_code == 200
        csp = login_resp.headers.get("Content-Security-Policy", "")
        assert "script-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        script_directive = next(
            (part.strip() for part in csp.split(";") if part.strip().startswith("script-src")), ""
        )
        assert "unsafe-inline" not in script_directive
        assert not inline_script_re.search(login_resp.text)
        assert not inline_handler_re.search(login_resp.text)
        assert "/static/js/login.js" in login_resp.text
        assert client.get("/static/js/login.js").status_code == 200

        # 2. Authenticate and inspect main dashboard HTML
        assert client.post("/api/auth/login", json={"password": "csp-test-password"}).status_code == 200
        idx_resp = client.get("/")
        assert idx_resp.status_code == 200
        assert "script-src 'self'" in idx_resp.headers.get("Content-Security-Policy", "")
        assert not inline_script_re.search(idx_resp.text)
        assert not inline_handler_re.search(idx_resp.text)
        for tab_id in ("tab-ask", "tab-knowledge", "tab-import", "tab-settings"):
            assert f'id="{tab_id}"' in idx_resp.text

        # 3. Swagger /docs remains exempt from strict CSP
        docs_resp = client.get("/docs")
        assert docs_resp.status_code == 200
        assert "Content-Security-Policy" not in docs_resp.headers

        # 4. PWA Service Worker & every precached asset returns HTTP 200
        sw_resp = client.get("/service-worker.js")
        assert sw_resp.status_code == 200
        assert f"engramvault-shell-v{UI_VERSION}" in sw_resp.text
        precache_match = re.search(r"PRECACHE_ASSETS\s*=\s*\[([\s\S]*?)\]", sw_resp.text)
        assert precache_match is not None
        assets = re.findall(r"""['"]([^'"]+)['"]""", precache_match.group(1))
        assert len(assets) >= 15
        for asset in assets:
            r_asset = client.get(asset)
            assert r_asset.status_code == 200, f"Precached asset failed: {asset}"

        # 5. i18n endpoint serves both EN and IT dictionaries
        for lang in ("en", "it"):
            r_lang = client.get("/api/i18n", params={"lang": lang})
            assert r_lang.status_code == 200
            payload = r_lang.json()
            assert payload["default_lang"] == lang
            assert "tab_ask" in payload["locales"][lang]["ui"]


def test_restore_refuses_live_server_lock_unless_forced(tmp_path: Path):
    db_path = tmp_path / "live_vault.db"
    app = create_app(db_path)
    backup_info = app.state.db.backup_to(backup_dir=tmp_path / "backups", keep=5)
    backup_file = Path(backup_info["path"])

    # While lifespan is active, .serve.lock is held -> restore must refuse
    with TestClient(app):
        with pytest.raises(RuntimeError, match="force"):
            Database.restore_from(backup_file, db_path)

        # CLI restore must also exit non-zero without --force
        with pytest.raises(SystemExit) as exc_info:
            cmd_restore(
                SimpleNamespace(backup_path=str(backup_file), db=str(db_path), master_key=None, force=False),
                None,
            )
        assert exc_info.value.code == 1

    # After server shutdown releases lock, restore succeeds cleanly
    res = Database.restore_from(backup_file, db_path)
    assert res["status"] == "success"
    assert res["integrity"] == "ok"


def test_docker_backup_script_exists_and_executable():
    script = REPO_ROOT / "deploy" / "docker-backup.sh"
    assert script.is_file()
    assert os.access(script, os.X_OK)
    content = script.read_text(encoding="utf-8")
    assert "engramvault.cli.main backup" in content
    assert ".engramvault.key" in content


# ---------------------------------------------------------------------------
# Issue #84: Knowledge vector cache, incremental chunk cache, async offload, close()
# ---------------------------------------------------------------------------


def test_knowledge_vector_cache_hits_invalidates_and_powers_dedup(tmp_path: Path):
    db = Database(tmp_path / "kv_cache.db")
    try:
        ent_id = db.upsert_entity("Proxmox Node", "homelab_infra")
        s1_id = db.insert_statement(
            StatementRecord(
                id="st-cache-1",
                entity_id=ent_id,
                statement_type="FACT",
                subject="Proxmox Node",
                predicate="uses",
                object="ZFS mirror pool",
                author="user",
                verification_status="USER_CONFIRMED",
            )
        )
        d1_id = db.insert_decision(
            DecisionRecord(
                id="dec-cache-1",
                topic="SQLite WAL mode",
                decision_text="Use SQLite WAL mode for concurrent reads and online VACUUM INTO backups",
                status="ADOPTED",
                decided_at="2026-10-01T10:00:00Z",
                author="user",
                verification_status="USER_CONFIRMED",
            )
        )

        # First search loads cache once; second search reuses cache (0 extra reloads)
        res1 = db.search_knowledge("Proxmox ZFS SQLite WAL", limit=5)
        assert any(s["id"] == s1_id for s in res1["statements"])
        assert any(d["id"] == d1_id for d in res1["decisions"])
        stmt_reloads_1 = db.knowledge_vector_cache._reloads["statements"]
        dec_reloads_1 = db.knowledge_vector_cache._reloads["decisions"]
        assert stmt_reloads_1 == 1
        assert dec_reloads_1 == 1

        db.search_knowledge("Proxmox ZFS SQLite WAL", limit=5)
        assert db.knowledge_vector_cache._reloads["statements"] == stmt_reloads_1
        assert db.knowledge_vector_cache._reloads["decisions"] == dec_reloads_1

        # Dedup reuses the exact same cached matrices without forcing reload
        dup_s = find_duplicate_statement(db, "Proxmox Node", "uses", "ZFS mirror pool")
        assert dup_s["is_duplicate"] is True
        dup_d = find_duplicate_decision(
            db, "SQLite WAL mode", "Use SQLite WAL mode for concurrent reads and online VACUUM INTO backups"
        )
        assert dup_d["is_duplicate"] is True
        assert db.knowledge_vector_cache._reloads["statements"] == stmt_reloads_1
        assert db.knowledge_vector_cache._reloads["decisions"] == dec_reloads_1

        # Mutation via verification.review & resolve_conflict invalidates cache
        s2_id = db.insert_statement(
            StatementRecord(
                id="st-cache-2",
                entity_id=ent_id,
                statement_type="FACT",
                subject="Proxmox Node",
                predicate="uses",
                object="NVMe RAID1",
                author="agent",
                verification_status="DISPUTED",
                conflict_json=json.dumps({"has_conflict": True, "conflicting_id": s1_id}),
            )
        )
        epoch_before = db.knowledge_vector_cache.epoch
        db.verification.resolve_conflict(s2_id, "keep_both", conflicting_id=s1_id)
        assert db.knowledge_vector_cache.epoch > epoch_before

        res2 = db.search_knowledge("Proxmox NVMe RAID1", limit=5)
        assert any(s["id"] == s2_id for s in res2["statements"])
        assert db.knowledge_vector_cache._reloads["statements"] > stmt_reloads_1

        # Deleting a decision invalidates and immediately removes it from search results
        assert db.delete_decision(d1_id) is True
        res3 = db.search_knowledge("SQLite WAL mode", limit=5)
        assert not any(d["id"] == d1_id for d in res3["decisions"])
    finally:
        db.close()


def test_hybrid_searcher_incremental_chunk_append_and_full_reload_on_delete(tmp_path: Path):
    db = Database(tmp_path / "inc_chunks.db")
    try:
        eng = EmbeddingEngine(backend_mode="native")
        searcher = HybridSearcher(db, embedder=eng)

        c1 = NormalizedConversation(
            assistant="chatgpt",
            title="Proxmox Setup",
            date="2026-10-01T10:00:00Z",
            external_ref="conv-1",
            messages=[NormalizedMessage(role="user", text="Proxmox VE homelab cluster with Docker")],
        )
        t1 = c1.messages[0].text
        c1_id = db.insert_conversation_with_chunks(c1, [(0, t1, eng.embed_to_blob(t1))])

        hits1 = searcher.search_vector("Proxmox Docker", limit=5)
        assert any(h["conversation_id"] == c1_id for h in hits1)
        assert searcher._full_reloads == 1
        assert searcher._incremental_appends == 0

        # Inserting a new conversation performs incremental append (no full reload)
        c2 = NormalizedConversation(
            assistant="claude",
            title="WireGuard VPN",
            date="2026-10-02T10:00:00Z",
            external_ref="conv-2",
            messages=[NormalizedMessage(role="user", text="WireGuard split tunnel VPN peer config")],
        )
        t2 = c2.messages[0].text
        c2_id = db.insert_conversation_with_chunks(c2, [(0, t2, eng.embed_to_blob(t2))])

        hits2 = searcher.search_vector("WireGuard VPN", limit=5)
        assert any(h["conversation_id"] == c2_id for h in hits2)
        assert searcher._full_reloads == 1
        assert searcher._incremental_appends == 1

        # Appending a new message to existing conversation also stays incremental
        c2_updated = NormalizedConversation(
            assistant="claude",
            title="WireGuard VPN",
            date="2026-10-02T10:00:00Z",
            external_ref="conv-2",
            messages=[
                NormalizedMessage(role="user", text="WireGuard split tunnel VPN peer config"),
                NormalizedMessage(role="assistant", text="Configure AllowedIPs for subnet routing"),
            ],
        )
        t2_b = c2_updated.messages[1].text
        upd = db.update_conversation_with_chunks(
            c2_id,
            c2_updated,
            [(0, t2, eng.embed_to_blob(t2)), (1, t2_b, eng.embed_to_blob(t2_b))],
            append_only=True,
        )
        assert upd["incremental"] is True
        hits3 = searcher.search_vector("AllowedIPs subnet routing", limit=5)
        assert any("AllowedIPs" in h["chunk_text"] for h in hits3)
        assert searcher._full_reloads == 1
        assert searcher._incremental_appends == 2

        # Deleting a conversation triggers a full matrix reload and purges stale rows
        assert db.delete_conversation(c1_id) is True
        hits4 = searcher.search_vector("Proxmox Docker", limit=5)
        assert not any(h["conversation_id"] == c1_id for h in hits4)
        assert searcher._full_reloads == 2
    finally:
        db.close()


def test_blocking_agent_and_security_routes_are_sync_def(tmp_path: Path):
    app = create_app(tmp_path / "routes_sync.db")
    try:
        expected_sync = {
            ("POST", "/api/v1/agent/check_conflict"),
            ("POST", "/api/v1/agent/relation"),
            ("GET", "/login"),
            ("GET", "/api/themes"),
            ("POST", "/api/themes/active"),
            ("POST", "/api/themes"),
            ("DELETE", "/api/themes/{theme_id}"),
            ("GET", "/api/onboarding/mcp-config"),
        }
        def _iter_routes(route_list):
            for r in route_list:
                orig = getattr(r, "original_router", None)
                if orig is not None:
                    yield from _iter_routes(orig.routes)
                else:
                    yield r

        found = set()
        for route in _iter_routes(app.routes):
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None) or set()
            endpoint = getattr(route, "endpoint", None)
            if not path or endpoint is None:
                continue
            for method in methods:
                pair = (method.upper(), path)
                if pair in expected_sync:
                    assert not inspect.iscoroutinefunction(endpoint), (
                        f"Route {pair} must be sync `def` to avoid blocking asyncio event loop"
                    )
                    found.add(pair)
        assert found == expected_sync
    finally:
        app.state.db.close()


def test_database_close_and_lifespan_cleanup(tmp_path: Path):
    db_path = tmp_path / "close_test.db"
    db = Database(db_path)
    db.get_connection()

    def _worker():
        db.get_connection().execute("SELECT 1").fetchone()

    t = threading.Thread(target=_worker)
    t.start()
    t.join()

    assert len(db._open_conns) >= 2
    closed = db.close()
    assert closed >= 2
    assert len(db._open_conns) == 0

    with Database(db_path) as ctx_db:
        ctx_db.get_connection().execute("SELECT 1").fetchone()
        assert len(ctx_db._open_conns) == 1
    assert len(ctx_db._open_conns) == 0

    app = create_app(tmp_path / "lifespan_close.db")
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert len(app.state.db._open_conns) >= 1
    assert len(app.state.db._open_conns) == 0


# ---------------------------------------------------------------------------
# Issue #85: Query-scoped Core Memory Blocks, draft helper, docs, FastEmbed smoke
# ---------------------------------------------------------------------------


def test_query_scoped_core_memory_blocks_filtering(tmp_path: Path):
    db = Database(tmp_path / "scoped_blocks.db")
    try:
        db.create_memory_block(
            label="core_profile",
            title="Core Profile",
            content="Global user profile.",
            category=None,
        )
        db.create_memory_block(
            label="active_projects",
            title="Active Projects",
            content="EngramVault roadmap.",
            category="project",
        )
        db.create_memory_block(
            label="audio_workflow",
            title="Audio Studio Workflow",
            content="Antelope Zen Go and Reaper DAW.",
            category="audio_pro_studio",
        )
        db.create_memory_block(
            label="pc_hardware",
            title="PC Hardware",
            content="Workstation RAM and GPU specs.",
            category="hardware_pc",
        )

        e_proj = db.upsert_entity("EngramVault", "project")
        db.insert_statement(
            StatementRecord(
                id="fact-ev",
                entity_id=e_proj,
                statement_type="FACT",
                subject="EngramVault",
                predicate="version",
                object="3.1.0",
                author="user",
                verification_status="USER_CONFIRMED",
            )
        )
        e_audio = db.upsert_entity("Antelope Zen Go", "audio_pro_studio")
        db.insert_statement(
            StatementRecord(
                id="fact-audio",
                entity_id=e_audio,
                statement_type="FACT",
                subject="Antelope Zen Go",
                predicate="owned_by_user",
                object="true",
                author="user",
                verification_status="USER_CONFIRMED",
            )
        )

        # 1. Query "engramvault": includes global + project, excludes audio_pro_studio AND hardware_pc
        #    (verifies word-boundary matching so "ram" inside "engramvault" does not trigger hardware_pc!)
        ctx_ev = db.build_agent_context(query="engramvault")
        labels_ev = {b["label"] for b in ctx_ev["memory_blocks"]}
        assert labels_ev == {"core_profile", "active_projects"}

        # 2. Query "audio studio": includes global + audio_workflow
        ctx_audio = db.build_agent_context(query="audio studio")
        labels_audio = {b["label"] for b in ctx_audio["memory_blocks"]}
        assert labels_audio == {"core_profile", "audio_workflow"}

        # 3. include_all_blocks=True overrides query filtering
        ctx_all = db.build_agent_context(query="engramvault", include_all_blocks=True)
        assert {b["label"] for b in ctx_all["memory_blocks"]} == {
            "core_profile",
            "active_projects",
            "audio_workflow",
            "pc_hardware",
        }

        # 4. Empty query preserves all active blocks
        ctx_empty = db.build_agent_context()
        assert len(ctx_empty["memory_blocks"]) == 4

        # 5. MCP tool engramvault_get_context respects query scoping & include_all_blocks
        planner = QueryPlanner(db)
        mcp_scoped = handle_mcp_tool_call(
            "engramvault_get_context", {"query": "engramvault"}, db=db, planner=planner
        )
        assert {b["label"] for b in mcp_scoped["structuredContent"]["memory_blocks"]} == {
            "core_profile",
            "active_projects",
        }
        mcp_all = handle_mcp_tool_call(
            "engramvault_get_context",
            {"query": "engramvault", "include_all_blocks": True},
            db=db,
            planner=planner,
        )
        assert len(mcp_all["structuredContent"]["memory_blocks"]) == 4
    finally:
        db.close()


def test_draft_memory_block_updates_rest_and_cli(tmp_path: Path):
    db_path = tmp_path / "draft_blocks.db"
    app = create_app(db_path)
    db = app.state.db
    app.state.security_mgr.update_config(
        web_password="draft-password", api_token_required=True, custom_api_token="ev_draft_tok"
    )

    block = db.create_memory_block(
        label="active_projects",
        title="Active Projects",
        content="- **EngramVault** (stack): FastAPI + SQLite",
        max_chars=160,
        category="project",
    )

    e_proj = db.upsert_entity("EngramVault", "project")
    # Already covered in block -> should be deduplicated out of draft
    db.insert_statement(
        StatementRecord(
            id="st-existing",
            entity_id=e_proj,
            statement_type="FACT",
            subject="EngramVault",
            predicate="stack",
            object="FastAPI + SQLite",
            author="user",
            verification_status="USER_CONFIRMED",
            verified_at="2099-01-01T00:00:00Z",
        )
    )
    # New verified project fact -> should be proposed
    db.insert_statement(
        StatementRecord(
            id="st-new-proj",
            entity_id=e_proj,
            statement_type="FACT",
            subject="EngramVault",
            predicate="release",
            object="v3.1.0",
            author="user",
            verification_status="USER_CONFIRMED",
            verified_at="2099-01-02T00:00:00Z",
        )
    )
    # Unrelated category -> must NOT be proposed for category="project"
    e_audio = db.upsert_entity("Reaper DAW", "audio_pro_studio")
    db.insert_statement(
        StatementRecord(
            id="st-other-cat",
            entity_id=e_audio,
            statement_type="FACT",
            subject="Reaper DAW",
            predicate="owned_by_user",
            object="true",
            author="user",
            verification_status="USER_CONFIRMED",
            verified_at="2099-01-02T00:00:00Z",
        )
    )
    # Long verified project decision -> tests budget overflow handling
    db.insert_decision(
        DecisionRecord(
            id="dec-new-proj",
            topic="EngramVault CI",
            decision_text="Add mypy typechecking, frontend CSP verification, and cached FastEmbed smoke checks on every pull request in GitHub Actions",
            status="ADOPTED",
            decided_at="2099-01-02T01:00:00Z",
            author="user",
            verification_status="USER_CONFIRMED",
            verified_at="2099-01-02T01:00:00Z",
        )
    )

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"password": "draft-password"}).status_code == 200
        res = client.get("/api/memory-blocks/active_projects/draft-updates")
        assert res.status_code == 200
        draft = res.json()
        assert draft["label"] == "active_projects"
        assert draft["new_facts_count"] == 1
        assert draft["new_decisions_count"] == 1
        assert any("v3.1.0" in line for line in draft["candidate_lines"])
        assert not any("Reaper DAW" in line for line in draft["candidate_lines"])
        assert not any("FastAPI + SQLite" in line for line in draft["candidate_lines"])
        assert "v3.1.0" in draft["suggested_append"]
        assert draft["overflow_count"] == 1  # Long decision overflows 160-char budget
        assert draft["fits_budget"] is False
        assert len(draft["suggested_content"]) <= block["max_chars"]

        # 404 on unknown block
        assert client.get("/api/memory-blocks/does_not_exist/draft-updates").status_code == 404

    # CLI draft-block --apply appends the fitting lines cleanly
    cli_db = Database(db_path)
    try:
        cmd_draft_block(
            SimpleNamespace(label="active_projects", limit=20, since=None, apply=True),
            cli_db,
        )
    finally:
        cli_db.close()
    check_db = Database(db_path)
    try:
        updated = check_db.get_memory_block("active_projects")
        assert updated is not None
        assert "v3.1.0" in updated["content"]
        assert updated["used_chars"] <= updated["max_chars"]
    finally:
        check_db.close()


def test_architecture_docs_record_jev_and_regex_decision():
    for doc_name in ("ARCHITECTURE.md", "ARCHITECTURE.it.md"):
        text = (REPO_ROOT / doc_name).read_text(encoding="utf-8")
        assert "Jev System 1" in text
        assert "extractor.py" in text
        assert "v4.0" in text


def test_fastembed_smoke(tmp_path: Path):
    if (os.getenv("ENGRAMVAULT_EMBEDDING_BACKEND") or "").lower() != "fastembed":
        pytest.skip("Set ENGRAMVAULT_EMBEDDING_BACKEND=fastembed to run FastEmbed ONNX smoke")

    eng = EmbeddingEngine(backend_mode="fastembed")
    assert eng.active_backend == "fastembed"
    sim_related = eng.similarity(
        "SQLite database backup with VACUUM INTO",
        "Copia di sicurezza del database SQLite",
    )
    sim_unrelated = eng.similarity(
        "SQLite database backup with VACUUM INTO",
        "Ricetta della pasta alla carbonara con guanciale",
    )
    assert sim_related > sim_unrelated + 0.15

    db = Database(tmp_path / "fastembed_smoke.db")
    try:
        searcher = HybridSearcher(db, embedder=eng)
        c = NormalizedConversation(
            assistant="chatgpt",
            title="Backup Strategy",
            date="2026-10-01T10:00:00Z",
            external_ref="fe-1",
            messages=[NormalizedMessage(role="user", text="We use SQLite VACUUM INTO for atomic online backups.")],
        )
        t = c.messages[0].text
        db.insert_conversation_with_chunks(c, [(0, t, eng.embed_to_blob(t))])
        hits = searcher.search_vector("copia di sicurezza database SQLite", limit=3)
        assert len(hits) == 1
        assert hits[0]["vector_similarity"] > 0.35
    finally:
        db.close()
