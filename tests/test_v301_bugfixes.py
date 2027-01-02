"""Regression tests for v3.0.1 bugfixes (#80, #81, #82)."""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.cli import main as cli_main
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.knowledge.enricher import KnowledgeEnricher
from engramvault.llm.client import LLMClient
from engramvault.settings.manager import SettingsManager
from engramvault.sync.antigravity import AntigravitySyncer
from engramvault.sync.claude_code import ClaudeCodeSyncer
from engramvault.web.app import create_app


def _bootstrap_client(tmp_path: Path):
    db_path = tmp_path / "vault.db"
    app = create_app(db_path)
    admin = TestClient(app)
    anon = TestClient(app)
    token = app.state.security_mgr.bootstrap_path.read_text(encoding="utf-8").strip()
    r = admin.post(
        "/api/auth/bootstrap",
        headers={"Authorization": f"Bearer {token}"},
        json={"password": "StrongPassword123!", "agent_policy": "protected"},
    )
    assert r.status_code == 200
    return app, admin, anon


# ---------------------------------------------------------------------------
# Issue #80: partial_conflict in remote syncers & incremental re-enrichment
# ---------------------------------------------------------------------------


def test_issue80_antigravity_sync_partial_conflict_marks_only_non_conflicting(tmp_path, monkeypatch):
    ag_dir = tmp_path / "antigravity"
    ok_file = ag_dir / "brain" / "conv-ok" / ".system_generated" / "logs" / "transcript.jsonl"
    bad_file = ag_dir / "brain" / "conv-bad" / ".system_generated" / "logs" / "transcript.jsonl"
    for fp in (ok_file, bad_file):
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(
            json.dumps({"type": "USER_INPUT", "content": "Hello", "created_at": "2026-01-01T00:00:00Z"}) + "\n",
            encoding="utf-8",
        )

    state_file = tmp_path / "ag_state.json"

    def fake_post(url, file_path, form_fields=None, api_token=None, timeout=60):
        return {
            "status": "partial_conflict",
            "imported": 1,
            "skipped": 1,
            "conflicts_count": 1,
            "conflicts": [{"external_ref": "conv-bad", "title": "Bad", "reason": "append_only"}],
        }

    monkeypatch.setattr("engramvault.sync.antigravity.post_multipart_file", fake_post)
    syncer = AntigravitySyncer(
        antigravity_dir=ag_dir,
        state_file=state_file,
        remote_url="http://localhost:5006",
        api_token="ev-write-token",
    )
    res = syncer.sync()
    assert res["status"] == "partial_error"
    assert res["synced_count"] == 1
    assert res["error_count"] == 1

    # Second scan must NOT re-include conv-ok (no infinite loop)
    remaining = syncer.scan_changed_files()
    assert [p.parent.parent.parent.name for p in remaining] == ["conv-bad"]


def test_issue80_claude_code_sync_partial_conflict_marks_only_non_conflicting(tmp_path, monkeypatch):
    proj_dir = tmp_path / "claude_projects" / "my-proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    ok_file = proj_dir / "sess-ok.jsonl"
    bad_file = proj_dir / "sess-bad.jsonl"
    line = json.dumps({"type": "user", "content": "hi", "timestamp": "2026-01-01T00:00:00Z"}) + "\n"
    ok_file.write_text(line, encoding="utf-8")
    bad_file.write_text(line, encoding="utf-8")

    state_file = tmp_path / "cc_state.json"

    def fake_post(url, file_path, form_fields=None, api_token=None, timeout=60):
        return {
            "status": "partial_conflict",
            "imported": 1,
            "skipped": 1,
            "conflicts_count": 1,
            "conflicts": [{"external_ref": "sess-bad", "title": "Bad", "reason": "append_only"}],
        }

    monkeypatch.setattr("engramvault.sync.claude_code.post_multipart_file", fake_post)
    syncer = ClaudeCodeSyncer(
        projects_dir=tmp_path / "claude_projects",
        state_file=state_file,
        remote_url="http://localhost:5006",
        api_token="ev-write-token",
    )
    res = syncer.sync()
    assert res["status"] == "partial_error"
    assert res["synced_count"] == 1
    assert res["error_count"] == 1

    remaining = syncer.scan_changed_files()
    assert [p.stem for p in remaining] == ["sess-bad"]


def test_issue80_appended_conversation_reenters_enrichment_and_processes_new_turns(tmp_path):
    db = Database(tmp_path / "inc_enrich.db")
    conv_v1 = NormalizedConversation(
        assistant="antigravity",
        title="Ongoing Session",
        date="2026-01-01T10:00:00Z",
        external_ref="sess-ongoing",
        messages=[
            NormalizedMessage(role="user", text="Initial turn about Proxmox VE.", ts="2026-01-01T10:00:00Z"),
            NormalizedMessage(role="assistant", text="Noted Proxmox VE.", ts="2026-01-01T10:00:10Z"),
        ],
    )
    conv_id = db.insert_conversation_with_chunks(
        conv_v1, [(0, conv_v1.messages[0].text, None), (1, conv_v1.messages[1].text, None)]
    )

    mock_llm = MagicMock(spec=LLMClient)
    mock_llm.is_configured.return_value = True
    mock_llm.model = "mock-llm"
    prompts_seen = []

    def fake_chat(messages, **kwargs):
        prompt = messages[0]["content"]
        prompts_seen.append(prompt)
        if "WireGuard VPN" in prompt:
            return json.dumps({
                "entities": [{"name": "WireGuard VPN", "category": "homelab_infra"}],
                "facts": [{"subject": "WireGuard VPN", "predicate": "installed_on", "object": "VM 102"}],
                "claims": [],
                "decisions": [],
            })
        return json.dumps({
            "entities": [{"name": "Proxmox VE", "category": "homelab_infra"}],
            "facts": [{"subject": "Proxmox VE", "predicate": "owned_by_user", "object": "true"}],
            "claims": [],
            "decisions": [],
        })

    mock_llm.chat_completion.side_effect = fake_chat
    enricher = KnowledgeEnricher(db, llm=mock_llm, delay_between_calls=0)

    res1 = enricher.run_batch()
    assert res1["processed"] == 1
    assert db.count_unenriched_conversations() == 0
    meta1 = json.loads(db.get_conversation(conv_id)["metadata_json"])
    assert meta1["enriched"] is True
    assert meta1["enriched_message_count"] == 2

    # Append 2 new turns incrementally
    conv_v2 = NormalizedConversation(
        assistant="antigravity",
        title="Ongoing Session",
        date="2026-01-01T10:00:00Z",
        external_ref="sess-ongoing",
        messages=[
            *conv_v1.messages,
            NormalizedMessage(role="user", text="Now I configured WireGuard VPN on VM 102.", ts="2026-01-01T11:00:00Z"),
            NormalizedMessage(role="assistant", text="Great, WireGuard VPN on VM 102.", ts="2026-01-01T11:00:10Z"),
        ],
    )
    upd = db.update_conversation_with_chunks(
        conv_id,
        conv_v2,
        [(2, conv_v2.messages[2].text, None), (3, conv_v2.messages[3].text, None)],
        append_only=True,
    )
    assert upd["incremental"] is True
    assert db.count_unenriched_conversations() == 1

    res2 = enricher.run_batch()
    assert res2["processed"] == 1
    assert db.count_unenriched_conversations() == 0
    meta2 = json.loads(db.get_conversation(conv_id)["metadata_json"])
    assert meta2["enriched_message_count"] == 4

    wg_stmts = db.get_statements(subject="WireGuard VPN")
    assert len(wg_stmts) == 1
    assert wg_stmts[0]["object"] == "VM 102"

    # Malformed metadata_json does not break unenriched queries
    with db.get_connection() as conn:
        conn.execute("UPDATE conversations SET metadata_json = '{bad json' WHERE id = ?", (conv_id,))
        conn.commit()
    assert db.count_unenriched_conversations() == 1


# ---------------------------------------------------------------------------
# Issue #81: Safe --rebuild, entity rename sync + 409, update_block audit
# ---------------------------------------------------------------------------


def test_issue81_rebuild_preserves_confirmed_and_manual_knowledge_unless_wipe_all(tmp_path):
    db = Database(tmp_path / "rebuild.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Chat",
        date="2026-01-01T00:00:00Z",
        external_ref="c1",
        messages=[NormalizedMessage(role="user", text="Hi", ts="2026-01-01T00:00:00Z")],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [(0, "Hi", None)])
    db.mark_conversation_enriched(conv_id, "mock", 1)

    ent_manual = db.upsert_entity("ManualServer", "homelab_infra")
    ent_confirmed = db.upsert_entity("ConfirmedHost", "homelab_infra")
    ent_pending = db.upsert_entity("PendingNoise", "general")

    db.insert_statement(
        StatementRecord(
            id="s-manual",
            entity_id=ent_manual,
            statement_type="FACT",
            subject="ManualServer",
            predicate="ip_address",
            object="192.168.1.220",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="s-conv-confirmed",
            entity_id=ent_confirmed,
            statement_type="FACT",
            subject="ConfirmedHost",
            predicate="os",
            object="Ubuntu 24.04",
            author="assistant",
            source_conversation_id=conv_id,
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="s-conv-pending",
            entity_id=ent_pending,
            statement_type="FACT",
            subject="PendingNoise",
            predicate="uses",
            object="Temp",
            author="assistant",
            source_conversation_id=conv_id,
            verification_status="PENDING",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-manual",
            topic="Database",
            decision_text="Use SQLite WAL",
            status="ADOPTED",
            decided_at="2026-01-01T00:00:00Z",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-conv-pending",
            topic="Temp",
            decision_text="Try foo",
            status="EVALUATING",
            decided_at="2026-01-01T00:00:00Z",
            author="assistant",
            source_conversation_id=conv_id,
            verification_status="PENDING",
        )
    )

    # Default rebuild (wipe_all=False) preserves USER_CONFIRMED & manual records
    summary = db.reset_knowledge_layer()
    assert summary["wipe_all"] == 0
    assert db.count_unenriched_conversations() == 1

    stmt_ids = {s["id"] for s in db.get_statements()}
    assert stmt_ids == {"s-manual", "s-conv-confirmed"}
    dec_ids = {d["id"] for d in db.get_decisions()}
    assert dec_ids == {"d-manual"}
    ent_names = {e["name"] for e in db.get_entities()}
    assert ent_names == {"ManualServer", "ConfirmedHost"}

    # Explicit wipe_all=True removes everything
    db.reset_knowledge_layer(wipe_all=True)
    assert db.get_statements() == []
    assert db.get_decisions() == []
    assert db.get_entities() == []


def test_issue81_entity_rename_propagates_to_statements_fts_embeddings_and_409(tmp_path):
    app, admin, _ = _bootstrap_client(tmp_path)
    db: Database = app.state.db

    old_id = db.upsert_entity("OldHost", "homelab_infra")
    other_id = db.upsert_entity("OtherHost", "homelab_infra")
    app_id = db.upsert_entity("EngramVault", "project")

    stmt_subj_id = db.insert_statement(
        StatementRecord(
            id="stmt-subj",
            entity_id=old_id,
            statement_type="FACT",
            subject="OldHost",
            predicate="ip_address",
            object="192.168.1.201",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    rel_id = db.insert_relation(
        RelationRecord(id="rel-obj", from_entity_id=app_id, to_entity_id=old_id, relation_type="runs_on"),
        verification_status="USER_CONFIRMED",
    )

    # Rename OldHost -> NewProxmoxNode
    r_ok = admin.patch(f"/api/entities/{old_id}", json={"name": "NewProxmoxNode"})
    assert r_ok.status_code == 200

    with db.get_connection() as conn:
        s1 = conn.execute("SELECT subject, embedding, embedding_space_id FROM statements WHERE id=?", (stmt_subj_id,)).fetchone()
        s2 = conn.execute("SELECT object, embedding, embedding_space_id FROM statements WHERE id=?", (rel_id,)).fetchone()
    assert s1["subject"] == "NewProxmoxNode"
    assert s1["embedding"] is None and s1["embedding_space_id"] is None
    assert s2["object"] == "NewProxmoxNode"
    assert s2["embedding"] is None and s2["embedding_space_id"] is None

    # FTS5 reflects the renamed entity immediately
    hits = db.search_knowledge("NewProxmoxNode")
    hit_ids = {s["id"] for s in hits["statements"]}
    assert stmt_subj_id in hit_ids
    assert rel_id in hit_ids

    # Collision with existing entity returns 409 Conflict (not 500)
    r_conflict = admin.patch(f"/api/entities/{old_id}", json={"name": "OtherHost"})
    assert r_conflict.status_code == 409

    # Blank name returns 400
    r_blank = admin.patch(f"/api/entities/{old_id}", json={"name": "   "})
    assert r_blank.status_code == 400
    assert other_id


def test_issue81_update_block_writes_verification_events_rest_and_mcp(tmp_path):
    app, admin, anon = _bootstrap_client(tmp_path)
    db: Database = app.state.db
    blk = db.create_memory_block(label="homelab_topology", title="Homelab", content="v1", max_chars=500)

    # 1. REST PATCH via admin session -> reviewer = 'user'
    r_rest = admin.patch(
        "/api/memory-blocks/homelab_topology",
        json={"content": "v2", "operation": "replace"},
    )
    assert r_rest.status_code == 200

    # 2. MCP engramvault_update_block via memory:curate token -> reviewer = 'authorized_agent'
    cred = admin.post("/api/security/credentials", json={"name": "curator", "scopes": ["memory:curate"]})
    assert cred.status_code == 201
    curate_headers = {"Authorization": f"Bearer {cred.json()['token']}"}
    r_mcp = anon.post(
        "/mcp",
        headers=curate_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "engramvault_update_block",
                "arguments": {"label": "homelab_topology", "content": "v3", "operation": "append"},
            },
        },
    )
    assert r_mcp.status_code == 200
    assert r_mcp.json()["result"].get("isError") is not True

    with db.get_connection() as conn:
        events = [
            dict(r)
            for r in conn.execute(
                "SELECT record_kind, record_id, action, reviewer, previous_status, resulting_status "
                "FROM verification_events WHERE record_kind = 'memory_block' AND record_id = ? ORDER BY id ASC",
                (blk["id"],),
            ).fetchall()
        ]
    assert len(events) == 2
    assert events[0]["action"] == "update_block:replace"
    assert events[0]["reviewer"] == "user"
    assert events[1]["action"] == "update_block:append"
    assert events[1]["reviewer"] == "authorized_agent"


# ---------------------------------------------------------------------------
# Issue #82: SW ?v= caching, reverse-proxy HTTPS headers, CLI regressions, docs
# ---------------------------------------------------------------------------


def test_issue82_service_worker_handles_versioned_query_assets():
    sw = Path("engramvault/web/static/service-worker.js").read_text(encoding="utf-8")
    assert "&& !url.search)" not in sw
    assert "ignoreSearch: true" in sw
    assert "cache.put(url.pathname" in sw


def test_issue82_cli_enrich_provider_uses_settings_manager_and_reindex_prints_counts(
    tmp_path, monkeypatch, capsys
):
    db_path = tmp_path / "cli82.db"
    db = Database(db_path)
    db.set_setting("api_key:gemini", "AIza-test-gemini-key")
    db.set_setting("base_url:gemini", "https://generativelanguage.googleapis.com")

    captured = {}

    class FakeEnricher:
        def __init__(self, db_arg, llm=None, delay_between_calls=0.1):
            captured["provider"] = llm.provider_name
            captured["model"] = llm.model
            captured["configured"] = llm.is_configured()
            captured["api_key"] = llm.api_key
            self.status = {"extractor_model": llm.model}

        def run_batch(self, limit=None, rebuild=False, delay=0.1, wipe_all=False):
            captured["rebuild"] = rebuild
            captured["wipe_all"] = wipe_all
            return {"processed": 0, "total_to_process": 0, "new_facts": 0, "new_decisions": 0}

    monkeypatch.setattr("engramvault.knowledge.enricher.KnowledgeEnricher", FakeEnricher)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engramvault",
            "--db",
            str(db_path),
            "enrich",
            "--provider",
            "gemini",
            "--model",
            "gemini-2.5-flash",
            "--wipe-all",
        ],
    )
    cli_main()
    assert captured["provider"] == "gemini"
    assert captured["model"] == "gemini-2.5-flash"
    assert captured["configured"] is True
    assert captured["api_key"] == "AIza-test-gemini-key"
    assert captured["rebuild"] is True
    assert captured["wipe_all"] is True

    # CLI reindex prints real reindexed_chunks / statements / decisions counts
    def fake_reindex(db_arg, engine, batch_size=64):
        return {
            "status": "success",
            "reindexed_chunks": 12,
            "reindexed_statements": 4,
            "reindexed_decisions": 2,
            "index_status": {
                "index": {"completed": 12, "total": 12},
                "reindex": {"failed": 1},
            },
        }

    monkeypatch.setattr("engramvault.search.reindex.reindex_database_embeddings", fake_reindex)
    monkeypatch.setattr(sys, "argv", ["engramvault", "--db", str(db_path), "reindex"])
    cli_main()
    out = capsys.readouterr().out
    assert "12" in out
    assert "4" in out
    assert "2" in out
    assert "Falliti              : 1" in out


def test_issue82_serve_passes_proxy_headers_and_https_proxy_sets_secure_cookie(tmp_path, monkeypatch):
    import uvicorn
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    db_path = tmp_path / "proxy.db"
    captured = {}

    def fake_uvicorn_run(app, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_uvicorn_run)
    monkeypatch.setattr(sys, "argv", ["engramvault", "--db", str(db_path), "serve", "--port", "8080"])
    cli_main()
    assert captured["proxy_headers"] is True
    assert "192.168.0.0/16" in captured["forwarded_allow_ips"]
    assert "172.16.0.0/12" in captured["forwarded_allow_ips"]

    # Verify ProxyHeadersMiddleware honors X-Forwarded-Proto: https from Docker/LAN reverse proxy IPs
    app = create_app(tmp_path / "proxy_https.db")
    wrapped = ProxyHeadersMiddleware(app, trusted_hosts=captured["forwarded_allow_ips"])
    client = TestClient(wrapped, client=("172.18.0.1", 54321))
    boot_token = app.state.security_mgr.bootstrap_path.read_text(encoding="utf-8").strip()

    r_boot = client.post(
        "/api/auth/bootstrap",
        headers={
            "Authorization": f"Bearer {boot_token}",
            "Host": "engramvault.home.gaskb.net",
            "X-Forwarded-Proto": "https",
        },
        json={"password": "ProxyHttpsPassword123!", "agent_policy": "protected"},
    )
    assert r_boot.status_code == 200
    set_cookie = r_boot.headers.get("set-cookie", "")
    assert "Secure" in set_cookie
    session_cookie = r_boot.cookies.get("memoria_session")
    assert session_cookie

    # Simulate reverse proxy forwarding the browser's Secure cookie + X-Forwarded-Proto: https
    r_mcp = client.get(
        "/api/onboarding/mcp-config",
        headers={
            "Host": "engramvault.home.gaskb.net",
            "X-Forwarded-Proto": "https",
            "Cookie": f"memoria_session={session_cookie}",
        },
    )
    assert r_mcp.status_code == 200
    assert r_mcp.json()["mcp_url"] == "https://engramvault.home.gaskb.net/mcp"


def test_issue82_docs_and_gemini_live_fetch_aligned(monkeypatch):
    for arch_file in ("ARCHITECTURE.md", "ARCHITECTURE.it.md"):
        txt = Path(arch_file).read_text(encoding="utf-8")
        assert "paraphrase-multilingual-MiniLM-L12-v2" in txt
        assert "multilingual-e5-small" not in txt

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-flash-latest",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            }

    monkeypatch.setattr("engramvault.settings.manager.httpx.get", lambda *a, **kw: FakeResp())
    models = SettingsManager._fetch_gemini_models("fake-key")
    assert "gemini-2.5-flash" in models
    assert "gemini-flash-latest" in models
