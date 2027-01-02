import sqlite3
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from engramvault.db.engine import Database
from engramvault.security.auth import COOKIE_NAME, SecurityManager
from engramvault.web.app import create_app


def bootstrap(app, client, open_lan=False):
    code = app.state.security_mgr.bootstrap_path.read_text().strip()
    response = client.post(
        "/api/auth/bootstrap",
        headers={"Authorization": f"Bearer {code}"},
        json={
            "password": "test-bootstrap-password",
            "agent_policy": "open_lan" if open_lan else "protected",
        },
    )
    assert response.status_code == 200
    assert not app.state.security_mgr.bootstrap_path.exists()
    assert (
        client.post(
            "/api/auth/bootstrap",
            headers={"Authorization": f"Bearer {code}"},
            json={"password": "another-password"},
        ).status_code
        == 401
    )


def credential(client, scopes):
    response = client.post("/api/security/credentials", json={"name": "synthetic", "scopes": scopes})
    assert response.status_code == 201
    return response.json()


def headers(record):
    return {"Authorization": f"Bearer {record['token']}"}


def mcp(client, token, tool):
    return client.post(
        "/mcp",
        headers=headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": {
                    "query": "synthetic",
                    "subject": "Synthetic",
                    "predicate": "version",
                    "object_value": "1",
                },
            },
        },
    )


def test_protected_bootstrap_and_scoped_matrix(tmp_path, monkeypatch):
    app = create_app(tmp_path / "vault.db")
    admin, anonymous = TestClient(app), TestClient(app)
    assert app.state.security_mgr.bootstrap_path.stat().st_mode & 0o777 == 0o600
    for path in ("/api/settings", "/api/security/status", "/api/stats", "/api/v1/agent/context", "/mcp"):
        assert anonymous.get(path).status_code == 401
    assert "one-time" in anonymous.get("/").text.lower()
    assert anonymous.post("/api/auth/login", json={"password": "anything"}).status_code == 401
    bootstrap(app, admin)
    read = credential(admin, ["memory:read"])
    write = credential(admin, ["memory:write"])
    curate = credential(admin, ["memory:curate"])
    manager = credential(admin, ["admin"])
    assert anonymous.get("/api/v1/agent/context", headers=headers(read)).status_code == 200
    assert anonymous.get("/api/stats", headers=headers(read)).status_code == 200
    for path in (
        "/api/settings",
        "/api/security/status",
        "/api/security/credentials",
        "/api/onboarding/mcp-config",
    ):
        assert anonymous.get(path, headers=headers(read)).status_code == 403
    payload = {"subject": "Synthetic", "predicate": "version", "object_value": "1"}
    assert (
        anonymous.post("/api/v1/agent/remember", json=payload, headers=headers(read)).status_code == 403
    )
    monkeypatch.setenv("ENGRAMVAULT_TRUSTED_WRITE_TOKEN", "test-trusted")
    proposal = anonymous.post(
        "/api/v1/agent/remember",
        json=payload,
        headers={**headers(write), "X-EngramVault-Trusted-Write-Token": "test-trusted"},
    )
    assert proposal.status_code == 200
    assert proposal.json()["verification_status"] == "PENDING"
    review = {"action": "confirm", "items": [{"kind": "statement", "id": proposal.json()["id"]}]}
    assert anonymous.post("/api/curation/review", json=review, headers=headers(write)).status_code == 403
    assert (
        anonymous.post("/api/curation/review", json=review, headers=headers(curate)).status_code == 200
    )
    assert anonymous.get("/api/security/credentials", headers=headers(manager)).status_code == 200
    assert anonymous.get("/api/v1/agent/context", headers=headers(manager)).status_code == 403
    assert mcp(anonymous, read, "engramvault_remember_fact").json()["error"]["code"] == -32003
    assert mcp(anonymous, read, "engramvault_search").json()["result"]
    assert mcp(anonymous, write, "engramvault_search").json()["error"]["code"] == -32003
    assert mcp(anonymous, write, "engramvault_remember_fact").json()["result"]
    listing = admin.get("/api/security/credentials")
    assert read["token"] not in listing.text
    with app.state.db.get_connection() as conn:
        assert read["token"] not in str(conn.execute("SELECT * FROM agent_credentials").fetchone())
    assert admin.delete(f"/api/security/credentials/{read['id']}").status_code == 200
    assert anonymous.get("/api/v1/agent/context", headers=headers(read)).status_code == 401
    assert mcp(anonymous, read, "engramvault_search").status_code == 401


def test_explicit_open_lan_keeps_web_protected_and_rejects_bad_credentials(tmp_path):
    app = create_app(tmp_path / "open.db")
    admin, anonymous = TestClient(app), TestClient(app)
    bootstrap(app, admin, open_lan=True)
    assert anonymous.get("/api/v1/agent/context").status_code == 200
    assert (
        anonymous.get("/api/v1/agent/context", headers={"Authorization": "Bearer evk_bad"}).status_code
        == 401
    )
    assert anonymous.get("/api/settings").status_code == 401
    assert anonymous.get("/api/stats").status_code == 401


def test_old_cookie_rotation_and_backup_strip(tmp_path):
    db = Database(tmp_path / "old.db")
    db.set_setting("security_access_policy", "legacy")
    app = create_app(db.db_path)
    old_manager = SecurityManager(db)
    old_cookie = old_manager.create_session_cookie_value()
    client = TestClient(app)
    bootstrap(app, client)
    assert not old_manager.is_valid_session_cookie(old_cookie)
    anonymous = TestClient(app, cookies={COOKIE_NAME: old_cookie})
    assert anonymous.get("/api/security/status").status_code == 401
    credential(client, ["memory:read"])
    backup = tmp_path / "stripped.db"
    db.backup_to(backup, strip_secrets=True)
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT count(*) FROM agent_credentials").fetchone()[0] == 0


def test_concurrent_bootstrap_only_one_winner(tmp_path):
    app = create_app(tmp_path / "concurrent.db")
    manager = app.state.security_mgr
    code = manager.bootstrap_path.read_text().strip()

    def attempt(_):
        return manager.complete_bootstrap(code, "concurrent-password", True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [False, True]


def test_offline_assets_and_no_dynamic_precache(tmp_path):
    client = TestClient(create_app(tmp_path / "offline.db"))
    login = client.get("/")
    assert "cdn.tailwindcss.com" not in login.text
    for asset in ("css/tailwind.css", "vendor/marked.min.js", "vendor/purify.min.js", "offline.html"):
        response = client.get("/static/" + asset)
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
    sw = client.get("/service-worker.js").text
    assert "'/static/offline.html'" in sw and "'/'," not in sw
    assert "url.origin !== self.location.origin" in sw
    assert client.get("/api/settings").headers["cache-control"] == "no-store"


def test_migration_preserves_legacy_access_and_revocation(tmp_path):
    path = tmp_path / "legacy.db"
    db = Database(path)
    db.set_settings(
        {"security_api_token": "legacy-existing-token", "security_api_token_required": "true"}
    )
    with db.get_connection() as conn:
        conn.execute("DROP TABLE agent_credentials")
        conn.execute("DELETE FROM settings WHERE key='security_access_policy'")
        conn.execute("PRAGMA user_version=3")
    app = create_app(path)
    client = TestClient(app)
    assert app.state.db.get_schema_version() >= 4
    assert app.state.security_mgr.is_legacy_policy()
    assert client.get("/api/v1/agent/context").status_code == 401
    legacy_headers = {"Authorization": "Bearer legacy-existing-token"}
    assert client.get("/api/v1/agent/context", headers=legacy_headers).status_code == 200
    assert "legacy-existing-token" not in client.get("/api/security/status", headers=legacy_headers).text
    created = client.post(
        "/api/security/credentials",
        headers=legacy_headers,
        json={"name": "migration test", "scopes": ["memory:read"]},
    ).json()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(
            pool.map(
                lambda _: app.state.security_mgr.credentials.authenticate(created["token"]) is not None,
                range(8),
            )
        )
    assert (
        client.delete("/api/security/credentials/" + created["id"], headers=legacy_headers).status_code
        == 200
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert not any(
            pool.map(
                lambda _: app.state.security_mgr.credentials.authenticate(created["token"]) is not None,
                range(8),
            )
        )
    assert (
        client.get("/api/v1/agent/context", params={"api_key": "legacy-existing-token"}).status_code
        == 401
    )


def test_status_and_validation_do_not_echo_secrets(tmp_path):
    app = create_app(tmp_path / "secrets.db")
    admin, guest = TestClient(app), TestClient(app)
    bootstrap(app, admin)
    read = credential(admin, ["memory:read"])
    app.state.planner.jev.stats["last_error"] = "https://example.invalid/?key=private-value"
    app.state.db.set_setting("jev_base_url", "https://example.invalid/?key=private-value")
    response = guest.get("/api/stats", headers=headers(read))
    assert response.status_code == 200 and "private-value" not in response.text
    secret = "sensitive-password-" * 30
    response = admin.post("/api/security/config", json={"web_password": secret})
    assert response.status_code == 422 and secret not in response.text
