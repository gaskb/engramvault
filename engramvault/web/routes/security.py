"""
Security, Authentication, Theme Studio & Onboarding Routes (Issue #26 / Q-01, S-04, S-05, A-02).
"""

from typing import Any, Dict, Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from engramvault.config import API_VERSION, APP_VERSION, MCP_PROTOCOL_VERSION, DEFAULT_LANG
from engramvault.i18n import get_locale_bundle
from engramvault.security.auth import COOKIE_NAME, SecurityManager
from engramvault.security.credentials import ADMIN
from engramvault.security.rate_limit import AuthRateLimiter
from engramvault.themes import ThemeManager


class AuthLoginRequest(BaseModel):
    password: str = Field(default="", max_length=256)


class UpdateSecurityConfigRequest(BaseModel):
    api_token_required: Optional[bool] = None
    custom_api_token: Optional[str] = Field(default=None, max_length=256)
    web_password: Optional[str] = Field(default=None, max_length=256)
    clear_web_password: bool = False
    legacy_token_enabled: Optional[bool] = None


class BootstrapRequest(BaseModel):
    password: str = Field(min_length=12, max_length=256)
    agent_policy: Literal["protected", "open_lan"] = "protected"


class CreateCredentialRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[Literal["memory:read", "memory:write", "memory:curate", "admin"]] = Field(min_length=1, max_length=4)


class SetActiveThemeRequest(BaseModel):
    palette: Optional[str] = Field(default=None, max_length=64)
    mode: Optional[str] = Field(default=None, max_length=16)


class CustomThemeRequest(BaseModel):
    id: Optional[str] = Field(default=None, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(default="Custom Theme", min_length=1, max_length=128)
    primary: str = Field(default="#10b981", pattern=r"^#[0-9a-fA-F]{6}$")
    primary_hover: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    secondary: str = Field(default="#6366f1", pattern=r"^#[0-9a-fA-F]{6}$")
    dark_bg: str = Field(default="#0c0f17", pattern=r"^#[0-9a-fA-F]{6}$")
    dark_card: str = Field(default="#161b26", pattern=r"^#[0-9a-fA-F]{6}$")
    dark_inner: str = Field(default="#10141d", pattern=r"^#[0-9a-fA-F]{6}$")
    dark_border: str = Field(default="#232d3f", pattern=r"^#[0-9a-fA-F]{6}$")
    light_bg: str = Field(default="#f4f7fb", pattern=r"^#[0-9a-fA-F]{6}$")
    light_card: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    light_inner: str = Field(default="#f8fafc", pattern=r"^#[0-9a-fA-F]{6}$")
    light_border: str = Field(default="#dbe3ee", pattern=r"^#[0-9a-fA-F]{6}$")


def get_security_mgr(request: Request) -> SecurityManager:
    """Returns the singleton SecurityManager attached to app.state (A-02)."""
    return request.app.state.security_mgr


def require_mutation_auth(request: Request) -> None:
    """
    Explicit dependency protecting /api/security/* and mutating CRUD routes (S-04 & S-05).
    Enforced whenever Web Password OR API Bearer Token is enabled.
    """
    mgr: SecurityManager = request.app.state.security_mgr
    if not mgr.is_request_authorized(request):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: valid Web Session or Authorization: Bearer <MEMORIA_API_TOKEN> required.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_admin(request: Request) -> None:
    manager = get_security_mgr(request)
    principal = manager.web_principal(request)
    if not principal:
        raise HTTPException(status_code=401, detail="Administrative authentication required")
    if not principal.allows(ADMIN):
        raise HTTPException(status_code=403, detail="Administrative scope required")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _resolve_rate_limiter(request: Request, default_limiter: AuthRateLimiter) -> AuthRateLimiter:
    return getattr(request.app.state, "auth_rate_limiter", default_limiter)


def build_security_router(
    security_mgr: SecurityManager,
    theme_mgr: ThemeManager,
    templates: Jinja2Templates,
    rate_limiter: Optional[AuthRateLimiter] = None,
) -> APIRouter:
    router = APIRouter()
    limiter = rate_limiter or AuthRateLimiter()

    @router.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, lang: str = DEFAULT_LANG):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "app_version": APP_VERSION,
                "api_version": API_VERSION,
                "mcp_version": MCP_PROTOCOL_VERSION,
                "bootstrap_required": security_mgr.needs_bootstrap(),
                "i18n": get_locale_bundle(lang[:2]).get("ui", {}),
            },
        )

    @router.post("/api/auth/bootstrap")
    def bootstrap(payload: BootstrapRequest, request: Request):
        client_ip = _client_ip(request)
        active_limiter = _resolve_rate_limiter(request, limiter)
        retry_after = active_limiter.check("bootstrap", client_ip)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many failed bootstrap attempts. Please try again later."},
                headers={"Retry-After": str(retry_after)},
            )
        token = security_mgr._extract_bearer_or_header_token(request)
        if not security_mgr.complete_bootstrap(token, payload.password, payload.agent_policy == "protected"):
            active_limiter.record_failure("bootstrap", client_ip)
            raise HTTPException(status_code=401, detail="Invalid or already-used bootstrap credential")
        active_limiter.record_success("bootstrap", client_ip)
        response = JSONResponse({"status": "success"})
        response.set_cookie(COOKIE_NAME, security_mgr.create_session_cookie_value(), httponly=True, samesite="lax", secure=request.url.scheme == "https", max_age=86400 * 30)
        return response

    @router.post("/api/auth/login")
    def auth_login(payload: AuthLoginRequest, request: Request):
        client_ip = _client_ip(request)
        active_limiter = _resolve_rate_limiter(request, limiter)
        retry_after = active_limiter.check("login", client_ip)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many failed login attempts. Please try again later."},
                headers={"Retry-After": str(retry_after)},
            )
        password = str(payload.password or "")
        cookie_val = security_mgr.login_cookie(password)
        if not cookie_val:
            active_limiter.record_failure("login", client_ip)
            raise HTTPException(status_code=401, detail="Invalid password")
        active_limiter.record_success("login", client_ip)
        resp = JSONResponse({"status": "success"})
        resp.set_cookie(
            key=COOKIE_NAME,
            value=cookie_val,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            max_age=86400 * 30,
        )
        return resp

    @router.post("/api/auth/logout")
    async def auth_logout():
        resp = JSONResponse({"status": "success"})
        resp.delete_cookie(key=COOKIE_NAME)
        return resp

    @router.get("/api/security/status", dependencies=[Depends(require_admin)])
    def get_security_status():
        return security_mgr.get_status()

    @router.post("/api/security/config", dependencies=[Depends(require_admin)])
    def update_security_config(payload: UpdateSecurityConfigRequest, request: Request):
        try:
            result = security_mgr.update_config(
                api_token_required=payload.api_token_required,
                custom_api_token=payload.custom_api_token,
                web_password=payload.web_password,
                clear_web_password=payload.clear_web_password,
                legacy_token_enabled=payload.legacy_token_enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        resp = JSONResponse(result)
        # Refresh active browser session cookie after password rotation so a logged-in admin is not logged out with 401 (#76)
        if payload.web_password and result.get("web_password_enabled") and request.cookies.get(COOKIE_NAME):
            resp.set_cookie(
                key=COOKIE_NAME,
                value=security_mgr.create_session_cookie_value(),
                httponly=True,
                samesite="lax",
                secure=request.url.scheme == "https",
                max_age=86400 * 30,
            )
        return resp

    @router.post("/api/security/token/generate", dependencies=[Depends(require_admin)])
    def generate_security_token():
        try:
            tok = security_mgr.generate_new_api_token()
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "success", "api_token": tok, **security_mgr.get_status()}

    @router.get("/api/security/credentials", dependencies=[Depends(require_admin)])
    def list_credentials():
        return {"credentials": security_mgr.credentials.list()}

    @router.post("/api/security/credentials", dependencies=[Depends(require_admin)], status_code=201)
    def create_credential(payload: CreateCredentialRequest):
        try:
            return security_mgr.credentials.create(payload.name, payload.scopes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/api/security/credentials/{credential_id}", dependencies=[Depends(require_admin)])
    def revoke_credential(credential_id: str):
        if not security_mgr.credentials.revoke(credential_id):
            raise HTTPException(status_code=404, detail="Credential not found or already revoked")
        return {"status": "revoked"}

    # --- Multi-Theme Engine Endpoints (Issue #20) ---

    @router.get("/api/themes")
    def list_themes():
        return theme_mgr.get_active_theme_info()

    @router.post("/api/themes/active", dependencies=[Depends(require_mutation_auth)])
    def set_active_theme(payload: SetActiveThemeRequest):
        return theme_mgr.set_active_theme(
            palette_id=payload.palette,
            mode=payload.mode,
        )

    @router.post("/api/themes", dependencies=[Depends(require_mutation_auth)])
    def save_custom_theme(payload: CustomThemeRequest):
        try:
            return theme_mgr.save_custom_theme(
                name=payload.name,
                primary=payload.primary,
                secondary=payload.secondary,
                dark_bg=payload.dark_bg,
                dark_card=payload.dark_card,
                light_bg=payload.light_bg,
                light_card=payload.light_card,
                theme_id=payload.id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/themes/{theme_id}", dependencies=[Depends(require_mutation_auth)])
    def delete_custom_theme(theme_id: str):
        return theme_mgr.delete_custom_theme(theme_id)

    @router.get("/api/onboarding/mcp-config", dependencies=[Depends(require_admin)])
    def get_onboarding_mcp_config(request: Request):
        base_url = str(request.base_url).rstrip("/")
        sec = security_mgr.get_status()
        mcp_url = f"{base_url}/mcp"
        headers: Dict[str, str] = {}
        if sec.get("api_token_required"):
            headers["Authorization"] = "Bearer <agent-credential>"
        server_entry: Dict[str, Any] = {"serverUrl": mcp_url}
        if headers:
            server_entry["headers"] = headers
        return {
            "mcp_url": mcp_url,
            "api_token_required": sec.get("api_token_required"),
            "config": {"mcpServers": {"engramvault": server_entry}},
        }

    return router
