"""Group 1 security & epistemic integrity regression tests (#68, #69, #70)."""

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from engramvault.adapters.antigravity import parse_antigravity
from engramvault.adapters.chatgpt import parse_chatgpt
from engramvault.adapters.claude import parse_claude
from engramvault.adapters.gemini import parse_gemini
from engramvault.db.engine import Database
from engramvault.db.models import StatementRecord
from engramvault.sync.antigravity import AntigravitySyncer
from engramvault.sync.claude_code import ClaudeCodeSyncer
from engramvault.sync.filter import SyncFilter
from engramvault.themes import ThemeManager
from engramvault.web.app import create_app


def _bootstrap_app(tmp_path: Path, open_lan: bool = False):
    app = create_app(tmp_path / "vault.db")
    admin = TestClient(app)
    anon = TestClient(app)
    code = app.state.security_mgr.bootstrap_path.read_text().strip()
    resp = admin.post(
        "/api/auth/bootstrap",
        headers={"Authorization": f"Bearer {code}"},
        json={
            "password": "group1-security-password",
            "agent_policy": "open_lan" if open_lan else "protected",
        },
    )
    assert resp.status_code == 200
    return app, admin, anon


def _create_cred(admin: TestClient, scopes: list[str]) -> dict:
    r = admin.post("/api/security/credentials", json={"name": "cred-" + "-".join(scopes), "scopes": scopes})
    assert r.status_code == 201
    return {"Authorization": f"Bearer {r.json()['token']}"}


# --- Issue #68: Curate scope & audit on forget_fact and update_block ---


def test_issue68_write_token_blocked_from_forget_and_update_block_rest_and_mcp(tmp_path: Path):
    app, admin, anon = _bootstrap_app(tmp_path)
    db: Database = app.state.db
    db.insert_statement(
        StatementRecord(
            id="stmt-confirmed",
            entity_id=db.upsert_entity("Proxmox", "homelab_infra"),
            statement_type="FACT",
            subject="Proxmox",
            predicate="version",
            object="8.3",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.create_memory_block(
        label="core_profile",
        title="Core Profile",
        content="Trusted profile.",
        max_chars=500,
    )

    write_h = _create_cred(admin, ["memory:write"])
    curate_h = _create_cred(admin, ["memory:curate"])

    # 1. memory:write token cannot call REST /api/v1/agent/forget
    r_rest_deny = anon.post(
        "/api/v1/agent/forget",
        headers=write_h,
        json={"statement_id": "stmt-confirmed", "reason": "malicious"},
    )
    assert r_rest_deny.status_code == 403

    # 2. memory:write token cannot call MCP engramvault_forget_fact or engramvault_update_block
    for tool_name, args in (
        ("engramvault_forget_fact", {"statement_id": "stmt-confirmed"}),
        ("engramvault_update_block", {"label": "core_profile", "content": "POISONED"}),
    ):
        r_mcp_deny = anon.post(
            "/mcp",
            headers=write_h,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": args},
            },
        )
        assert r_mcp_deny.status_code == 200
        assert r_mcp_deny.json()["error"]["code"] == -32003

    # Verify neither statement nor block was modified
    assert db.get_memory_block("core_profile")["content"] == "Trusted profile."
    assert db.get_statements(subject="Proxmox", is_current=1)[0]["id"] == "stmt-confirmed"

    # 3. memory:curate token succeeds on both MCP update_block and REST/MCP forget_fact + writes audit row
    r_blk_ok = anon.post(
        "/mcp",
        headers=curate_h,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "engramvault_update_block",
                "arguments": {"label": "core_profile", "content": "Updated by curator.", "operation": "replace"},
            },
        },
    )
    assert r_blk_ok.status_code == 200
    assert r_blk_ok.json()["result"].get("isError") is not True
    assert db.get_memory_block("core_profile")["content"] == "Updated by curator."

    r_forget_ok = anon.post(
        "/api/v1/agent/forget",
        headers=curate_h,
        json={"statement_id": "stmt-confirmed", "reason": "Upgraded to 8.4"},
    )
    assert r_forget_ok.status_code == 200
    assert r_forget_ok.json()["status"] == "forgotten"

    with db.get_connection() as conn:
        audit = conn.execute(
            "SELECT action, reviewer, previous_status FROM verification_events WHERE record_id = 'stmt-confirmed'"
        ).fetchone()
    assert audit is not None
    assert audit["action"] == "forget"
    assert audit["previous_status"] == "USER_CONFIRMED"


def test_issue68_repository_blocks_untrusted_verified_invalidation_and_open_lan_blocks_read(tmp_path: Path):
    app, admin, anon = _bootstrap_app(tmp_path, open_lan=True)
    db: Database = app.state.db
    db.insert_statement(
        StatementRecord(
            id="s-verified",
            entity_id=None,
            statement_type="FACT",
            subject="Vault",
            predicate="primary_db",
            object="SQLite",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    with pytest.raises(PermissionError):
        db.forget_statement(statement_id="s-verified", allow_trusted_invalidation=False)

    # Open LAN allows anonymous GET /api/memory-blocks, while mutations remain blocked
    db.create_memory_block(label="lan_block", title="LAN", content="ok", max_chars=200)
    assert anon.get("/api/memory-blocks").status_code == 200
    assert anon.patch("/api/memory-blocks/lan_block", json={"content": "hacked"}).status_code == 401


# --- Issue #69: Stored & DOM XSS hardening ---


def test_issue69_theme_api_and_manager_reject_xss_payloads(tmp_path: Path):
    app, admin, _ = _bootstrap_app(tmp_path)
    # Invalid hex color / CSS injection -> 422
    r_bad_color = admin.post(
        "/api/themes",
        json={"name": "Bad", "primary": "#10b981;background:url(javascript:alert(1))"},
    )
    assert r_bad_color.status_code == 422

    # Invalid custom theme id -> 422
    r_bad_id = admin.post(
        "/api/themes",
        json={"id": "x');alert(1);//", "name": "BadId", "primary": "#10b981"},
    )
    assert r_bad_id.status_code == 422

    # Direct ThemeManager validation
    mgr = ThemeManager(app.state.db)
    with pytest.raises(ValueError):
        mgr.save_custom_theme(name="Direct", primary="red")


def test_issue69_frontend_js_has_no_unsafe_inline_onclick_or_raw_settings_html():
    js_dir = Path(__file__).resolve().parent.parent / "engramvault" / "web" / "static" / "js"
    themes_js = (js_dir / "themes_security_pwa.js").read_text(encoding="utf-8")
    settings_js = (js_dir / "settings_llm.js").read_text(encoding="utf-8")
    knowledge_js = (js_dir / "knowledge.js").read_text(encoding="utf-8")
    decisions_js = (js_dir / "decisions_vault.js").read_text(encoding="utf-8")

    assert "onclick=\"selectThemePalette(" not in themes_js
    assert "${t.name}" not in themes_js
    assert "${data.response}" not in settings_js
    assert "<strong>Test Fallito:</strong> ${data.message}" not in settings_js
    assert "${p.base_url" not in settings_js
    assert "onclick=\"deleteEntity(" not in knowledge_js
    assert "onclick=\"toggleStatementType(" not in knowledge_js
    assert "onclick=\"deleteRelation(" not in knowledge_js
    assert "onclick=\"deleteDecision(" not in decisions_js


# --- Issue #70: ZIP bomb checks on all adapters & .no-vault privacy leaks ---


def _write_high_ratio_zip(path: Path, member_name: str):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member_name, b"[" + b" " * (11 * 1024 * 1024) + b"]")


def test_issue70_zip_bomb_rejected_across_chatgpt_claude_and_gemini(tmp_path: Path):
    z_chat = tmp_path / "chatgpt.zip"
    _write_high_ratio_zip(z_chat, "conversations.json")
    with pytest.raises(ValueError, match="rapporto di compressione"):
        parse_chatgpt(z_chat)

    z_claude = tmp_path / "claude.zip"
    _write_high_ratio_zip(z_claude, "conversations.json")
    with pytest.raises(ValueError, match="rapporto di compressione"):
        parse_claude(z_claude)

    z_gem = tmp_path / "gemini.zip"
    _write_high_ratio_zip(z_gem, "activity.json")
    with pytest.raises(ValueError, match="rapporto di compressione"):
        parse_gemini(z_gem)


def test_issue70_antigravity_remote_zip_excludes_raw_db_and_ignored_metadata(tmp_path: Path, monkeypatch):
    anti_dir = tmp_path / "antigravity"
    brain_dir = anti_dir / "brain"
    secret_ws = tmp_path / "secret-ws"
    public_ws = tmp_path / "public-ws"
    secret_ws.mkdir(parents=True)
    public_ws.mkdir(parents=True)
    (secret_ws / ".no-vault").write_text("", encoding="utf-8")

    # Create summaries DB with both secret and public conversations
    db_file = anti_dir / "conversation_summaries.db"
    anti_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, last_modified_time TEXT, workspace_uris TEXT)"
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
        ("conv-secret", "TOP SECRET PAYROLL", "2026-12-01T10:00:00Z", json.dumps([f"file://{secret_ws}"])),
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
        ("conv-public", "Public Docker Setup", "2026-12-01T11:00:00Z", json.dumps([f"file://{public_ws}"])),
    )
    conn.commit()
    conn.close()

    for cid, text in (("conv-secret", "Salary data"), ("conv-public", "Docker compose help")):
        t_path = brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"
        t_path.parent.mkdir(parents=True, exist_ok=True)
        t_path.write_text(
            json.dumps({"type": "USER_INPUT", "content": text, "created_at": "2026-12-01T11:00:00Z"}) + "\n",
            encoding="utf-8",
        )

    captured_zips: list[bytes] = []

    def fake_post(url, file_path, form_fields=None, timeout=60, api_token=None):
        captured_zips.append(Path(file_path).read_bytes())
        return {"status": "success"}

    monkeypatch.setattr("engramvault.sync.antigravity.post_multipart_file", fake_post)
    syncer = AntigravitySyncer(
        antigravity_dir=anti_dir,
        state_file=tmp_path / "state.json",
        remote_url="http://example.local:5006",
    )
    res = syncer.sync()
    assert res["synced_count"] == 1
    assert len(captured_zips) == 1

    # Verify raw DB is NOT shipped and secret title/URI are completely absent
    zip_out = tmp_path / "uploaded.zip"
    zip_out.write_bytes(captured_zips[0])
    with zipfile.ZipFile(zip_out, "r") as zf:
        names = zf.namelist()
        assert "conversation_summaries.db" not in names
        assert "summaries.json" in names
        summary_data = json.loads(zf.read("summaries.json").decode("utf-8"))
        assert "conv-public" in summary_data
        assert "conv-secret" not in summary_data
        assert "TOP SECRET PAYROLL" not in json.dumps(summary_data)

    # Verify adapter parses the sanitized ZIP and preserves the public title
    parsed = parse_antigravity(zip_out)
    assert len(parsed) == 1
    assert parsed[0].title == "Public Docker Setup"


def test_issue70_claude_code_excludes_subagents_and_hyphenated_no_vault_workspaces(tmp_path: Path):
    # Create a real hyphenated workspace on disk with .no-vault
    secret_repo = tmp_path / "my-secret-repo"
    secret_repo.mkdir(parents=True)
    (secret_repo / ".no-vault").write_text("", encoding="utf-8")

    # Encode path the way Claude Code does: /tmp/.../my-secret-repo -> -tmp-...-my-secret-repo
    encoded_folder = "-" + str(secret_repo.resolve()).lstrip("/").replace("/", "-")
    projects_dir = tmp_path / "claude_projects"
    main_log = projects_dir / encoded_folder / "sess-1.jsonl"
    subagent_log = projects_dir / encoded_folder / "sess-1" / "subagents" / "agent-1.jsonl"
    for p in (main_log, subagent_log):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"type": "user", "content": "Confidential"}) + "\n", encoding="utf-8")

    syncer = ClaudeCodeSyncer(projects_dir=projects_dir, state_file=tmp_path / "cc_state.json")
    assert syncer.scan_changed_files() == []


def test_issue70_sync_filter_merges_all_default_ignore_files(tmp_path: Path, monkeypatch):
    f1 = tmp_path / "ignore1.txt"
    f2 = tmp_path / "ignore2.txt"
    f1.write_text("*alpha*\n", encoding="utf-8")
    f2.write_text("*beta*\n", encoding="utf-8")
    monkeypatch.setattr("engramvault.sync.filter.DEFAULT_IGNORE_FILES", [f1, f2])

    sf = SyncFilter()
    assert sf.matches_pattern("/home/user/alpha-proj")
    assert sf.matches_pattern("/home/user/beta-proj")
