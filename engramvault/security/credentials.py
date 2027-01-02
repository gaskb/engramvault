"""Revocable, individually scoped agent credentials stored as SHA-256 digests."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from typing import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

READ = "memory:read"
WRITE = "memory:write"
CURATE = "memory:curate"
ADMIN = "admin"
SCOPES = frozenset({READ, WRITE, CURATE, ADMIN})
PREFIX = "evk_"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Principal:
    scopes: frozenset[str]
    kind: str

    def allows(self, scope: str | None) -> bool:
        return scope is None or scope in self.scopes


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CredentialStore:
    def __init__(self, db):
        self.db = db

    def create(self, name: str, scopes: Sequence[str]) -> dict:
        name = name.strip()
        selected = sorted(set(scopes))
        if not name or len(name) > 128 or not selected or not set(selected) <= SCOPES:
            raise ValueError("Invalid credential name or scopes")
        identifier = secrets.token_hex(12)
        token = f"{PREFIX}{identifier}.{secrets.token_urlsafe(32)}"
        created = _now()
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO agent_credentials(id,name,token_digest,scopes,created_at) VALUES (?,?,?,?,?)",
                (identifier, name, digest_token(token), json.dumps(selected), created),
            )
        logger.info("Agent credential created id=%s scopes=%s", identifier, ",".join(selected))
        return {
            "id": identifier,
            "name": name,
            "scopes": selected,
            "created_at": created,
            "token": token,
        }

    def authenticate(self, token: str) -> Principal | None:
        if not token.startswith(PREFIX) or len(token) > 128 or "." not in token:
            return None
        identifier = token[len(PREFIX) :].split(".", 1)[0]
        with self.db.get_connection() as conn:
            row = conn.execute(
                "SELECT token_digest,scopes FROM agent_credentials WHERE id=? AND revoked_at IS NULL",
                (identifier,),
            ).fetchone()
        if row and hmac.compare_digest(row["token_digest"], digest_token(token)):
            return Principal(frozenset(json.loads(row["scopes"])) & SCOPES, "scoped")
        return None

    def list(self) -> list[dict]:
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT id,name,scopes,created_at,revoked_at FROM agent_credentials ORDER BY created_at DESC"
            ).fetchall()
        return [{**dict(row), "scopes": json.loads(row["scopes"])} for row in rows]

    def revoke(self, identifier: str) -> bool:
        with self.db.get_connection() as conn:
            changed = conn.execute(
                "UPDATE agent_credentials SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                (_now(), identifier),
            ).rowcount
        if changed:
            logger.info("Agent credential revoked id=%s", identifier)
        return bool(changed)
