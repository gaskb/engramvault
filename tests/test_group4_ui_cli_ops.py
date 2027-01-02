"""Regression & feature tests for Group 4: #76 (Web UI/i18n/auth UX) and #77 (restore, backup UI, CLI, deploy)."""

import json
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.cli import main as cli_main
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.web.app import create_app


# ---------------------------------------------------------------------------
# Issue #76: i18n completeness, language switcher, auth UX, clipboard, DnD
# ---------------------------------------------------------------------------


def test_all_template_and_js_i18n_keys_exist_in_en_and_it():
    en = json.loads(Path("engramvault/i18n/locales/en.json").read_text(encoding="utf-8"))["ui"]
    it = json.loads(Path("engramvault/i18n/locales/it.json").read_text(encoding="utf-8"))["ui"]
    keys = set()
    for p in list(Path("engramvault/web/templates").rglob("*.html")) + list(
        Path("engramvault/web/static/js").rglob("*.js")
    ):
        txt = p.read_text(encoding="utf-8")
        for m in re.finditer(r'data-i18n(?:-placeholder)?="([^"]+)"', txt):
            keys.add(m.group(1))
        for m in re.finditer(r"\btr\(\s*['\"]([^'\"]+)['\"]\s*,", txt):
            keys.add(m.group(1))

    assert sorted(k for k in keys if k not in en) == []
    assert sorted(k for k in keys if k not in it) == []


def test_ui_js_and_template_hardening_for_issue_76():
    i18n_js = Path("engramvault/web/static/js/i18n_jev.js").read_text(encoding="utf-8")
    assert "window.currentLang = effLang" in i18n_js
    assert "#panel-" not in i18n_js
    assert "panel-entities" not in i18n_js

    themes_js = Path("engramvault/web/static/js/themes_security_pwa.js").read_text(encoding="utf-8")
    assert "navigator.clipboard.writeText" not in themes_js
    assert "copyToClipboard(" in themes_js
    assert "async function logoutSession()" in themes_js
    assert "async function loadBackupsList()" in themes_js
    assert "async function createAdminBackup()" in themes_js

    ingest_js = Path("engramvault/web/static/js/ingest.js").read_text(encoding="utf-8")
    assert "initIngestDropzone" in ingest_js
    assert "if (!res.ok)" in ingest_js

    core_js = Path("engramvault/web/static/js/core_query.js").read_text(encoding="utf-8")
    assert "function copyToClipboard" in core_js
    assert "e.key === 'Escape'" in core_js

    index_html = Path("engramvault/web/templates/index.html").read_text(encoding="utf-8")
    assert 'id="btn-logout-sidebar"' in index_html
    assert '<span data-i18n="onboarding_title">' in index_html

    tab_import = Path("engramvault/web/templates/partials/tab_import.html").read_text(encoding="utf-8")
    assert 'id="upload-dropzone"' in tab_import

    modals_html = Path("engramvault/web/templates/partials/modals.html").read_text(encoding="utf-8")
    assert modals_html.count('role="dialog" aria-modal="true"') == 5

    tab_settings = Path("engramvault/web/templates/partials/tab_settings.html").read_text(encoding="utf-8")
    assert 'id="admin-backups-list"' in tab_settings
    assert 'id="btn-create-backup"' in tab_settings
    assert 'id="custom-theme-modal" role="dialog" aria-modal="true"' in tab_settings


def test_mcp_onboarding_uses_engramvault_and_password_rotation_refreshes_cookie(tmp_path):
    db_path = tmp_path / "sec.db"
    app = create_app(db_path)
    client = TestClient(app)

    # Complete bootstrap to obtain admin cookie
    boot_file = Path(f"{db_path}.bootstrap")
    boot_token = boot_file.read_text(encoding="utf-8").strip()
    r_boot = client.post(
        "/api/auth/bootstrap",
        headers={"Authorization": f"Bearer {boot_token}"},
        json={"password": "InitialPassword123!", "agent_policy": "protected"},
    )
    assert r_boot.status_code == 200

    # /api/onboarding/mcp-config emits "engramvault" (not legacy "memoria")
    r_mcp = client.get("/api/onboarding/mcp-config")
    assert r_mcp.status_code == 200
    servers = r_mcp.json()["config"]["mcpServers"]
    assert "engramvault" in servers
    assert "memoria" not in servers

    # Changing web_password rotates signing secret AND refreshes active admin session cookie
    r_cfg = client.post(
        "/api/security/config",
        json={"api_token_required": True, "web_password": "RotatedPassword456!"},
    )
    assert r_cfg.status_code == 200
    r_status = client.get("/api/security/status")
    assert r_status.status_code == 200
    assert r_status.json()["web_password_enabled"] is True


# ---------------------------------------------------------------------------
# Issue #77: Restore command, master-key diagnostics, CLI fixes, packaging
# ---------------------------------------------------------------------------


def test_backup_wipe_and_restore_with_master_key_diagnostics(tmp_path, monkeypatch):
    monkeypatch.delenv("ENGRAMVAULT_MASTER_KEY", raising=False)
    monkeypatch.delenv("MEMORIA_MASTER_KEY", raising=False)

    db_path = tmp_path / "vault.db"
    db = Database(db_path)
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Restore Test Chat",
        date="2026-01-01",
        external_ref="r1",
        messages=[NormalizedMessage(role="user", text="Remember Proxmox IP 192.168.1.220")],
    )
    db.insert_conversation_with_chunks(conv, [(0, conv.messages[0].text, None)])
    db.set_setting("api_key:openai", "sk-secret-restore-test")

    backup_info = db.backup_to(backup_dir=tmp_path / "backups", keep=5)
    backup_file = Path(backup_info["path"])
    assert backup_file.exists()

    # 1. Corrupt/wipe target DB and restore with intact .engramvault.key
    db_path.write_text("corrupted", encoding="utf-8")
    res_ok = Database.restore_from(backup_file, db_path)
    assert res_ok["integrity"] == "ok"
    assert res_ok["master_key_ok"] is True
    assert res_ok["undecryptable_secrets"] == []
    assert res_ok["safety_snapshot"] is not None
    assert Path(res_ok["safety_snapshot"]).exists()

    restored_db = Database(db_path)
    assert restored_db.get_stats()["conversations"] == 1
    assert restored_db.get_setting("api_key:openai") == "sk-secret-restore-test"

    # 2. Restore onto a fresh directory WITHOUT .engramvault.key -> explicit missing key warning
    fresh_dir = tmp_path / "fresh_node"
    fresh_db_path = fresh_dir / "vault.db"
    res_missing = Database.restore_from(backup_file, fresh_db_path)
    assert res_missing["master_key_ok"] is False
    assert "api_key:openai" in res_missing["undecryptable_secrets"]
    assert "missing" in (res_missing["master_key_warning"] or "").lower()

    # 3. Restore with a mismatched explicit master key -> explicit mismatch warning
    res_mismatch = Database.restore_from(backup_file, fresh_db_path, master_key="wrong-passphrase")
    assert res_mismatch["master_key_ok"] is False
    assert "mismatch" in (res_mismatch["master_key_warning"] or "").lower()

    # 4. Invalid/corrupt backup file is rejected before overwriting target
    bad_backup = tmp_path / "not_a_db.db"
    bad_backup.write_text("not sqlite", encoding="utf-8")
    with pytest.raises(ValueError):
        Database.restore_from(bad_backup, db_path)


def test_cli_remote_sync_does_not_create_local_db_and_passes_api_token(tmp_path, monkeypatch):
    stray_db = tmp_path / "should_not_exist" / "vault.db"
    captured = {}

    class FakeSyncer:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.projects_dir = tmp_path

        def sync(self, dry_run=False):
            captured["dry_run"] = dry_run
            return {"status": "up_to_date", "changed_count": 0, "files": []}

    monkeypatch.setattr("engramvault.sync.claude_code.ClaudeCodeSyncer", FakeSyncer)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "engramvault",
            "--db",
            str(stray_db),
            "sync",
            "claude-code",
            "--remote",
            "http://192.168.1.220:5006",
            "--api-token",
            "ev-scoped-write-token",
            "--dry-run",
        ],
    )
    cli_main()

    assert not stray_db.exists()
    assert not Path(f"{stray_db}.bootstrap").exists()
    assert not (stray_db.parent / ".engramvault.key").exists()
    assert captured["db"] is None
    assert captured["api_token"] == "ev-scoped-write-token"
    assert captured["dry_run"] is True


def test_cli_decisions_status_filter_and_enrich_providers(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "cli_ops.db"
    db = Database(db_path)
    db.insert_decision(DecisionRecord("d1", "DB", "Use SQLite WAL", status="ADOPTED", decided_at="2026-01-01"))
    db.insert_decision(DecisionRecord("d2", "DB", "Use MySQL", status="ABANDONED", decided_at="2026-01-02"))

    monkeypatch.setattr(sys, "argv", ["engramvault", "--db", str(db_path), "decisions", "--status", "ADOPTED"])
    cli_main()
    out = capsys.readouterr().out
    assert "Use SQLite WAL" in out
    assert "Use MySQL" not in out

    # Enrich uses SettingsManager credentials & accepts openrouter/ollama
    db.set_setting("active_provider", "openrouter")
    db.set_setting("api_key:openrouter", "sk-or-test-key")
    captured_llm = {}

    class FakeEnricher:
        def __init__(self, db_arg, llm=None, delay_between_calls=0.1):
            captured_llm["provider"] = llm.provider_name
            captured_llm["configured"] = llm.is_configured()
            self.status = {"extractor_model": llm.model}

        def run_batch(self, limit=None, rebuild=False, delay=0.1):
            return {"processed": 0, "total_to_process": 0, "new_facts": 0, "new_decisions": 0}

    monkeypatch.setattr("engramvault.knowledge.enricher.KnowledgeEnricher", FakeEnricher)
    monkeypatch.setattr(sys, "argv", ["engramvault", "--db", str(db_path), "enrich", "--limit", "1"])
    cli_main()
    assert captured_llm["provider"] == "openrouter"
    assert captured_llm["configured"] is True


def test_packaging_dockerfile_and_deploy_scripts_hygiene():
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")
    assert "fastembed" in pyproject

    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "grep -Ev '^(pytest" in dockerfile
    assert "--start-period=60s" in dockerfile

    systemd_unit = Path("deploy/systemd/engramvault-sync.service").read_text(encoding="utf-8")
    assert "User=gas" not in systemd_unit
    assert "/home/gas" not in systemd_unit
    assert "sync claude-code" in systemd_unit
    assert "backup" in systemd_unit

    for fname in (
        "scripts/net.gaskb.engramvault.claude-code-sync.plist",
        "scripts/net.gaskb.engramvault.antigravity-sync.plist",
        "scripts/setup_claude_code_sync.sh",
        "scripts/setup_antigravity_sync.sh",
    ):
        txt = Path(fname).read_text(encoding="utf-8")
        assert "ENGRAMVAULT_API_TOKEN" in txt
