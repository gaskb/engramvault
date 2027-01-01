"""
EngramVault — Agent API Engine & Model Context Protocol (MCP) Server (Issue #11 / #8).

Supports:
1. In-process execution for FastAPI endpoints (`/api/v1/agent/*` and `POST /mcp` Streamable HTTP / SSE)
2. Standalone `stdio` MCP Server (`python -m engramvault.mcp_server`) that proxies to `ENGRAMVAULT_API_URL`
   (`http://localhost:5006`) with automatic local database fallback.
"""

import json
import os
import sys
from typing import Any, Dict, Optional

import httpx

from engramvault.config import DEFAULT_DB_PATH
from engramvault.db.engine import Database
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp.builders import build_agent_conversation_response, build_agent_search_response
from engramvault.mcp.handlers import handle_mcp_tool_call
from engramvault.mcp.schemas import MCP_INSTRUCTIONS, MCP_SERVER_INFO, MCP_TOOLS_SCHEMA
from engramvault.security.credentials import CURATE, READ, WRITE


def tool_scope(name: str) -> str:
    canonical = name.replace("memoria_", "engramvault_", 1) if name.startswith("memoria_") else name
    if canonical in {"engramvault_forget_fact", "engramvault_update_block"}:
        return CURATE
    if canonical in {
        "engramvault_remember_fact",
        "engramvault_remember_decision",
        "engramvault_remember_relation",
    }:
        return WRITE
    return READ

DEFAULT_REMOTE_URL = (
    os.environ.get("ENGRAMVAULT_API_URL")
    or os.environ.get("MEMORIA_API_URL")
    or os.environ.get("MEMORIA_PUBLIC_URL")
    or "http://localhost:8080"
).rstrip("/")


def handle_mcp_jsonrpc(
    payload: Dict[str, Any],
    db: Database,
    planner: QueryPlanner,
    base_url: str = DEFAULT_REMOTE_URL,
    trusted_write: bool = False,
    scopes: Optional[frozenset[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Processes a single MCP JSON-RPC 2.0 request and returns the JSON-RPC 2.0 response dict."""
    if not isinstance(payload, dict) or not isinstance(payload.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    method = payload.get("method", "")
    req_id = payload.get("id")
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}

    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        client_proto = params.get("protocolVersion", "2024-11-05")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": MCP_SERVER_INFO,
                "instructions": MCP_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [tool for tool in MCP_TOOLS_SCHEMA if scopes is None or tool_scope(tool["name"]) in scopes]}}

    if method == "tools/call":
        name = params.get("name", "")
        if not isinstance(name, str) or (scopes is not None and tool_scope(name) not in scopes):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Insufficient credential scope"}}
        call_result = handle_mcp_tool_call(
            name=params.get("name", ""),
            arguments=params.get("arguments") or {},
            db=db,
            planner=planner,
            base_url=base_url,
            trusted_write=trusted_write,
            can_curate=(scopes is None or CURATE in scopes),
        )
        return {"jsonrpc": "2.0", "id": req_id, "result": call_result}

    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _forward_to_remote_mcp(
    payload: Dict[str, Any],
    remote_url: str,
    api_token: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Forwards an MCP JSON-RPC request to the remote container (`http://localhost:5006/mcp`)."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = api_token or os.environ.get("ENGRAMVAULT_API_TOKEN") or os.environ.get("MEMORIA_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    trusted_token = os.environ.get("ENGRAMVAULT_TRUSTED_WRITE_TOKEN")
    if trusted_token:
        headers["X-EngramVault-Trusted-Write-Token"] = trusted_token

    resp = httpx.post(
        f"{remote_url}/mcp",
        json=payload,
        headers=headers,
        timeout=25.0,
    )
    resp.raise_for_status()
    raw = resp.text.strip()
    return json.loads(raw) if raw else None


def run_stdio_server():
    """Runs the MCP Server over stdio, forwarding to `MEMORIA_API_URL` (localhost:5006) with local SQLite fallback."""
    local_db: Optional[Database] = None
    local_planner: Optional[QueryPlanner] = None

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except Exception:
            continue

        try:
            resp = _forward_to_remote_mcp(payload, DEFAULT_REMOTE_URL)
        except httpx.HTTPStatusError:
            resp = {"jsonrpc": "2.0", "id": payload.get("id") if isinstance(payload, dict) else None, "error": {"code": -32003, "message": "Remote MCP access rejected"}}
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # A configured remote credential must never bypass authorization via filesystem fallback.
            if os.environ.get("ENGRAMVAULT_API_TOKEN") or os.environ.get("MEMORIA_API_TOKEN"):
                resp = {"jsonrpc": "2.0", "id": payload.get("id") if isinstance(payload, dict) else None, "error": {"code": -32000, "message": "Remote MCP unavailable"}}
                if resp is not None:
                    sys.stdout.write(json.dumps(resp) + "\n")
                    sys.stdout.flush()
                continue
            if local_db is None:
                local_db = Database(DEFAULT_DB_PATH)
                local_planner = QueryPlanner(local_db)
            from engramvault.security.auth import SecurityManager
            manager = SecurityManager(local_db)
            if manager.is_api_token_required():
                resp = {"jsonrpc": "2.0", "id": payload.get("id") if isinstance(payload, dict) else None, "error": {"code": -32003, "message": "Local MCP credentials required"}}
            else:
                resp = handle_mcp_jsonrpc(payload, local_db, local_planner, base_url=DEFAULT_REMOTE_URL, scopes=frozenset({READ, WRITE}))
        except Exception:
            resp = {"jsonrpc": "2.0", "id": payload.get("id") if isinstance(payload, dict) else None, "error": {"code": -32000, "message": "Remote MCP unavailable"}}

        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


__all__ = [
    "DEFAULT_REMOTE_URL",
    "MCP_SERVER_INFO",
    "MCP_INSTRUCTIONS",
    "MCP_TOOLS_SCHEMA",
    "build_agent_search_response",
    "build_agent_conversation_response",
    "handle_mcp_tool_call",
    "handle_mcp_jsonrpc",
    "run_stdio_server",
]

if __name__ == "__main__":
    run_stdio_server()
