from pathlib import Path

from fastapi.testclient import TestClient

from engramvault.web.app import create_app


ROOT = Path(__file__).resolve().parent.parent
TAILWIND_CSS = ROOT / "engramvault" / "web" / "static" / "css" / "tailwind.css"


def test_mobile_navigation_and_responsive_templates(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAMVAULT_EMBEDDING_BACKEND", "native")
    db_path = tmp_path / "vault.db"
    app = create_app(db_path=str(db_path))
    with TestClient(app) as client:
        bootstrap_token = (tmp_path / "vault.db.bootstrap").read_text(encoding="utf-8").strip()
        boot = client.post(
            "/api/auth/bootstrap",
            json={"password": "test-password-1234", "agent_policy": "protected"},
            headers={"Authorization": f"Bearer {bootstrap_token}"},
        )
        assert boot.status_code == 200
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

    assert 'id="mobile-nav-toggle"' in html
    assert 'id="sidebar-nav-panel"' in html
    assert 'id="mobile-bottom-nav"' in html
    assert 'id="mobile-tab-btn-ask"' in html
    assert 'id="mobile-tab-btn-knowledge"' in html
    assert 'id="mobile-tab-btn-decisions"' in html
    assert 'id="mobile-tab-btn-vault"' in html
    assert "max-h-[90dvh]" in html


def test_vendored_tailwind_css_includes_recent_classes():
    css = TAILWIND_CSS.read_text(encoding="utf-8")
    for token in (
        "bg-teal-600",
        "max-h-\\[90dvh\\]",
        "min-h-\\[44px\\]",
        "pb-20",
    ):
        assert token in css, f"Missing expected Tailwind utility {token} in tailwind.css"
