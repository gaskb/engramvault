"""
Security & Authentication Manager (Issues #15 & #22):
- Bearer Token (`MEMORIA_API_TOKEN` / DB setting) for `/api/v1/agent/*` and `/mcp`
- Optional Web UI Password (`MEMORIA_WEB_PASSWORD` / DB setting) with HttpOnly HMAC session cookie
  with random per-password PBKDF2 salt (S-02) and cryptographic timestamp expiration (S-06/S-07).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

from fastapi import Request

from engramvault.security.credentials import (
    ADMIN,
    CURATE,
    READ,
    WRITE,
    SCOPES,
    PREFIX,
    CredentialStore,
    Principal,
)

from engramvault.config import API_TOKEN as ENV_API_TOKEN
from engramvault.config import WEB_PASSWORD as ENV_WEB_PASSWORD

if TYPE_CHECKING:
    from engramvault.db.engine import Database

logger = logging.getLogger(__name__)

COOKIE_NAME = "memoria_session"
SESSION_MAX_AGE_SECONDS = 86400 * 30  # 30 days


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    """Hashes a password using PBKDF2-HMAC-SHA256 with a unique 16-byte random salt (S-02)."""
    active_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), active_salt.encode("utf-8"), 100_000
    ).hex()
    return f"pbkdf2_sha256${active_salt}${digest}"


def _verify_password_hash(candidate: str, stored_hash: str) -> bool:
    """Verifies candidate password against pbkdf2_sha256$salt$hash (or legacy hex hash)."""
    if not candidate or not stored_hash:
        return False
    if stored_hash.startswith("pbkdf2_sha256$"):
        parts = stored_hash.split("$", 2)
        if len(parts) != 3:
            return False
        _, salt, _ = parts
        expected = _hash_password(candidate, salt=salt)
        return hmac.compare_digest(expected, stored_hash)
    # Legacy fallback for hashes created before v2.1.0
    legacy = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), b"memoria_v1_salt", 100_000).hex()
    return hmac.compare_digest(legacy, stored_hash)


class SecurityManager:
    """Manages API Bearer Tokens and optional Web UI password protection."""

    def __init__(self, db: Database):
        self.db = db
        self._ensure_signing_secret()
        self.credentials = CredentialStore(db)
        if self.needs_bootstrap():
            self.ensure_bootstrap_file()

    def _ensure_signing_secret(self) -> str:
        # A previous open-LAN cookie must cease being valid in every worker upon rotation.
        secret = self.db.get_setting("security_signing_secret")
        if not secret:
            self.db.set_settings({"security_signing_secret": secrets.token_hex(32)}, insert_only=True)
            secret = self.db.get_setting("security_signing_secret")
        if not secret:
            raise RuntimeError("Unable to load session signing secret")
        return secret

    def is_legacy_policy(self) -> bool:
        return self.db.get_setting("security_access_policy") == "legacy"

    def legacy_token_enabled(self) -> bool:
        if ENV_API_TOKEN:
            return True
        value = self.db.get_setting("security_legacy_token_enabled")
        return self.is_legacy_policy() if value is None else value == "true"

    def needs_bootstrap(self) -> bool:
        return not self.is_web_password_enabled() and not (
            self.legacy_token_enabled()
            and self.is_api_token_required()
            and (ENV_API_TOKEN or self.db.get_setting("security_api_token"))
        )

    @property
    def bootstrap_path(self) -> Path:
        return self.db.db_path.with_name(self.db.db_path.name + ".bootstrap")

    def ensure_bootstrap_file(self) -> None:
        path = self.bootstrap_path
        try:
            fd = os.open(
                path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600
            )
        except FileExistsError:
            return
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
        logger.info("Bootstrap credential created; read the owner-only file on the vault host")

    def complete_bootstrap(self, token: str, password: str, agent_required: bool) -> bool:
        if not self.needs_bootstrap() or len(password.strip()) < 12:
            return False
        path = self.bootstrap_path
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd) as handle:
                expected = handle.read(128).strip()
        except OSError:
            return False
        if not token or not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            return False
        password_hash = _hash_password(password.strip())
        retain_legacy = self.legacy_token_enabled() and bool(
            ENV_API_TOKEN or self.db.get_setting("security_api_token")
        )
        with self.db.get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM settings WHERE key='security_web_password_hash' AND value<>''"
            ).fetchone():
                return False
            self.db.set_settings(
                {
                    "security_web_password_hash": password_hash,
                    "security_access_policy": "protected",
                    "security_api_token_required": str(agent_required).lower(),
                    "security_legacy_token_enabled": str(retain_legacy).lower(),
                    "security_signing_secret": secrets.token_hex(32),
                }
            )
        path.unlink(missing_ok=True)
        logger.info("Administrative bootstrap completed")
        return True

    def get_active_api_token(self) -> str:
        """Returns the active API token (env var takes precedence over DB setting)."""
        if ENV_API_TOKEN:
            return ENV_API_TOKEN
        tok = self.db.get_setting("security_api_token")
        if not tok:
            tok = f"mem_{secrets.token_urlsafe(24)}"
            self.db.set_setting("security_api_token", tok)
        self.db.set_setting("security_legacy_token_enabled", "true")
        return tok

    def is_api_token_required(self) -> bool:
        """True if Bearer token enforcement is active for /api/v1/agent/* and /mcp."""
        if ENV_API_TOKEN:
            return True
        val = self.db.get_setting("security_api_token_required")
        return not self.is_legacy_policy() if val is None else str(val).lower() in ("true", "1", "yes")

    def generate_new_api_token(self) -> str:
        if ENV_API_TOKEN:
            raise ValueError("Environment-managed legacy token cannot be rotated")
        tok = f"mem_{secrets.token_urlsafe(24)}"
        self.db.set_settings({"security_api_token": tok, "security_legacy_token_enabled": "true"})
        return tok

    def is_web_password_enabled(self) -> bool:
        if ENV_WEB_PASSWORD:
            return True
        pw_hash = self.db.get_setting("security_web_password_hash")
        return bool(pw_hash)

    def verify_web_password(self, candidate: str) -> bool:
        if not candidate:
            return False
        if ENV_WEB_PASSWORD:
            return hmac.compare_digest(candidate.encode(), ENV_WEB_PASSWORD.encode())
        pw_hash = self.db.get_setting("security_web_password_hash")
        if not pw_hash:
            return False
        return _verify_password_hash(candidate, pw_hash)

    def login_cookie(self, password: str) -> str | None:
        # Capture the signing key before checking the password; rotation invalidates any
        # cookie issued by an in-flight login using the previous password.
        secret = self._ensure_signing_secret()
        if not self.verify_web_password(password):
            return None
        return self.create_session_cookie_value(signing_secret=secret)

    def create_session_cookie_value(
        self,
        issued_at: Optional[int] = None,
        purpose: str = "authenticated",
        signing_secret: Optional[str] = None,
    ) -> str:
        secret = signing_secret or self._ensure_signing_secret()
        ts = int(issued_at if issued_at is not None else time.time())
        payload = f"{purpose}:{ts}"
        sig = hmac.HMAC(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def is_valid_session_cookie(
        self,
        cookie_val: Optional[str],
        max_age: int = SESSION_MAX_AGE_SECONDS,
        purpose: str = "authenticated",
    ) -> bool:
        """Verifies HMAC signature and expiration timestamp of a session cookie."""
        if not cookie_val or "." not in cookie_val:
            return False
        payload, sig = cookie_val.rsplit(".", 1)
        secret = self._ensure_signing_secret()
        expected = hmac.HMAC(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.encode(), expected.encode()):
            return False
        if ":" in payload:
            try:
                actual_purpose, ts_str = payload.split(":", 1)
                if actual_purpose != purpose:
                    return False
                issued_at = int(ts_str)
                now = int(time.time())
                if now - issued_at > max_age or issued_at > now + 300:
                    return False
            except ValueError:
                return False
        else:
            return False
        return True

    def verify_session_cookie(
        self, cookie_val: Optional[str], max_age: int = SESSION_MAX_AGE_SECONDS
    ) -> bool:
        if not self.is_web_password_enabled() and self.is_legacy_policy():
            return True
        return (
            self.is_valid_session_cookie(cookie_val, max_age=max_age)
            if self.is_web_password_enabled()
            else False
        )

    def _extract_bearer_or_header_token(self, request: Request) -> str:
        auth_header = request.headers.get("authorization", "") or request.headers.get(
            "Authorization", ""
        )
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        if request.headers.get("x-api-key"):
            return request.headers.get("x-api-key", "").strip()
        return ""

    def credential_principal(self, token: str) -> Principal | None:
        if not token or len(token) > 512:
            return None
        if token.startswith(PREFIX):
            return self.credentials.authenticate(token)
        if self.legacy_token_enabled():
            expected = ENV_API_TOKEN or self.db.get_setting("security_api_token")
            if expected and hmac.compare_digest(token.encode(), expected.encode()):
                scopes = {READ, WRITE}
                if not self.is_web_password_enabled():
                    scopes.add(ADMIN)
                return Principal(frozenset(scopes), "legacy")
        return None

    def agent_principal(self, request: Request) -> Principal | None:
        token = self._extract_bearer_or_header_token(request)
        if token or request.headers.get("authorization") or request.headers.get("x-api-key"):
            return self.credential_principal(token)
        if not self.is_api_token_required():
            return Principal(frozenset({READ, WRITE}), "open")
        return None

    def verify_bearer_token(self, request: Request, scope: str | None = READ) -> bool:
        principal = self.agent_principal(request)
        return bool(principal and principal.allows(scope))

    def web_principal(self, request: Request) -> Principal | None:
        token = self._extract_bearer_or_header_token(request)
        if token or request.headers.get("authorization") or request.headers.get("x-api-key"):
            return self.credential_principal(token)
        cookie = request.cookies.get(COOKIE_NAME)
        if self.is_web_password_enabled() and self.is_valid_session_cookie(cookie):
            return Principal(SCOPES, "session")
        if self.is_legacy_policy() and not self.is_web_password_enabled():
            if not self.is_api_token_required():
                return Principal(frozenset({READ, WRITE, CURATE}), "open")
            if self.is_valid_session_cookie(cookie, purpose="legacy_ui") or self.is_valid_session_cookie(
                cookie
            ):
                return Principal(frozenset({READ, WRITE}), "legacy_session")
            return Principal(frozenset({READ}), "legacy_read")
        return None

    def is_request_authorized(self, request: Request) -> bool:
        return self.web_principal(request) is not None

    def has_scope(self, request: Request, scope: str) -> bool:
        principal = self.web_principal(request)
        return bool(principal and principal.allows(scope))

    def update_config(
        self,
        api_token_required: Optional[bool] = None,
        custom_api_token: Optional[str] = None,
        web_password: Optional[str] = None,
        clear_web_password: bool = False,
        legacy_token_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if clear_web_password:
            raise ValueError("A Web password cannot be removed through security settings")
        if custom_api_token and custom_api_token.strip().startswith(PREFIX):
            raise ValueError("Reserved scoped credential prefix")
        if web_password is not None and web_password.strip() and len(web_password.strip()) < 12:
            raise ValueError("Web password must contain at least 12 characters")
        values = {}
        if legacy_token_enabled is not None:
            values["security_legacy_token_enabled"] = str(legacy_token_enabled).lower()
        if api_token_required is not None:
            values["security_api_token_required"] = str(api_token_required).lower()
        if custom_api_token and custom_api_token.strip():
            values["security_api_token"] = custom_api_token.strip()
            values["security_legacy_token_enabled"] = "true"
        if web_password and web_password.strip():
            values["security_web_password_hash"] = _hash_password(web_password.strip())
            values["security_signing_secret"] = secrets.token_hex(32)
        self.db.set_settings(values)
        if self.needs_bootstrap():
            self.ensure_bootstrap_file()
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        tok = (
            (ENV_API_TOKEN or self.db.get_setting("security_api_token") or "")
            if self.legacy_token_enabled()
            else ""
        )
        masked = f"••••{tok[-4:]}" if len(tok) > 16 else "••••"
        return {
            "legacy_token_enabled": self.legacy_token_enabled(),
            "access_policy": "legacy" if self.is_legacy_policy() else "protected",
            "bootstrap_required": self.needs_bootstrap(),
            "api_token_masked": masked,
            "api_token_required": self.is_api_token_required(),
            "env_api_token_set": bool(ENV_API_TOKEN),
            "web_password_enabled": self.is_web_password_enabled(),
            "env_web_password_set": bool(ENV_WEB_PASSWORD),
        }


def _get_mgr(request: Request, db: Database) -> SecurityManager:
    mgr = getattr(getattr(request, "app", None), "state", None)
    if mgr and hasattr(mgr, "security_mgr") and mgr.security_mgr is not None:
        return mgr.security_mgr
    return SecurityManager(db)


def verify_agent_request(request: Request, db: Database, scope: str | None = READ) -> bool:
    return _get_mgr(request, db).verify_bearer_token(request, scope)


def verify_web_session(request: Request, db: Database) -> bool:
    mgr = _get_mgr(request, db)
    cookie = request.cookies.get(COOKIE_NAME)
    return mgr.verify_session_cookie(cookie)


def trusted_write_authorized(request: Request) -> bool:
    """Optional separate credential for trusted agent proposals; default disabled."""
    expected = os.getenv("ENGRAMVAULT_TRUSTED_WRITE_TOKEN", "")
    supplied = request.headers.get("X-EngramVault-Trusted-Write-Token", "")
    mgr = request.app.state.security_mgr
    principal = mgr.agent_principal(request)
    return bool(
        expected
        and supplied
        and hmac.compare_digest(expected.encode(), supplied.encode())
        and principal
        and (principal.kind in ("legacy", "open") or principal.allows(CURATE))
    )
