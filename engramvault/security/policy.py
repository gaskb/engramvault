"""Authorization scopes for the browser API, with fail-closed administrative defaults."""

from engramvault.security.credentials import ADMIN, CURATE, READ, WRITE

_ADMIN_PREFIXES = ("/api/security", "/api/settings", "/api/admin", "/api/onboarding", "/api/jev")
_CURATE_PREFIXES = (
    "/api/statements",
    "/api/decisions",
    "/api/entities",
    "/api/relations",
    "/api/conversations",
    "/api/curation",
    "/api/memory-blocks",
)
_READ_POSTS = frozenset({"/api/query", "/api/statements/check-conflict"})


def web_api_scope(path: str, method: str) -> str:
    if path == "/api/ingest" and method == "POST":
        return WRITE
    if path.startswith(_ADMIN_PREFIXES):
        return ADMIN
    if method in ("GET", "HEAD", "OPTIONS") or path in _READ_POSTS:
        return READ
    if path.startswith(_CURATE_PREFIXES):
        return CURATE
    return ADMIN
