"""
Agent API v1 & Model Context Protocol (MCP) Server Routes (Issue #26 / Q-01, S-03).
"""

import asyncio
import json
import uuid
from typing import Any, List, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from engramvault.config import DEFAULT_LANG
from engramvault.db.engine import Database
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.extractor import guess_category
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.mcp_server import (
    MCP_SERVER_INFO,
    MCP_TOOLS_SCHEMA,
    build_agent_conversation_response,
    build_agent_search_response,
    handle_mcp_jsonrpc,
)
from engramvault.security.auth import trusted_write_authorized
from engramvault.security.credentials import CURATE, READ, WRITE
from engramvault.mcp_server import tool_scope
from engramvault.knowledge.remember import RememberRequest as AgentRememberRequest, remember


class AgentSearchRequest(BaseModel):
    query: str = Field(..., max_length=2000)
    limit: int = Field(default=10, ge=1, le=100)
    category: Optional[str] = Field(default=None, max_length=128)
    provider: Optional[str] = Field(default=None, max_length=128)


class AgentContextRequest(BaseModel):
    query: Optional[str] = Field(default=None, max_length=2000)
    q: Optional[str] = Field(default=None, max_length=2000)
    categories: Optional[Union[str, List[str]]] = None
    category: Optional[str] = Field(default=None, max_length=128)
    max_facts: int = Field(default=50, ge=1, le=500)
    max_decisions: int = Field(default=20, ge=1, le=200)
    blocks: Optional[Union[str, List[str]]] = None
    include_all_blocks: bool = Field(default=False)
    format: str = Field(default="json", max_length=16)


class AgentCheckConflictRequest(BaseModel):
    subject: str = Field(..., max_length=512)
    predicate: str = Field(default="owned_by_user", max_length=256)
    object_value: str = Field(..., max_length=4000)
    record_type: Literal["fact", "claim", "decision"] = Field(default="fact")
    category: Optional[str] = Field(default=None, max_length=128)


class AgentQueryRequest(BaseModel):
    query: str = Field(..., max_length=4000)
    mode: str = Field(default="auto", max_length=32)
    lang: str = Field(default=DEFAULT_LANG, max_length=8)


class AgentRelationRequest(BaseModel):
    from_entity: str = Field(..., max_length=512)
    relation_type: str = Field(default="relates_to", max_length=128)
    to_entity: str = Field(..., max_length=512)


class AgentForgetRequest(BaseModel):
    statement_id: Optional[str] = Field(default=None, max_length=128)
    subject: Optional[str] = Field(default=None, max_length=512)
    predicate: Optional[str] = Field(default=None, max_length=256)
    object_value: Optional[str] = Field(default=None, max_length=4000)
    reason: Optional[str] = Field(default=None, max_length=1000)


def build_agent_router(db: Database, planner: QueryPlanner) -> APIRouter:  # noqa: C901 (FastAPI router factory)
    router = APIRouter()

    def require_scope(request: Request, scope: str | None) -> None:
        principal = request.app.state.security_mgr.agent_principal(request)
        if principal is None:
            raise HTTPException(status_code=401, detail="Valid agent credential required", headers={"WWW-Authenticate": "Bearer"})
        if not principal.allows(scope):
            raise HTTPException(status_code=403, detail="Insufficient credential scope")

    def require_agent_auth(request: Request) -> None:
        require_scope(request, READ)

    def require_agent_write(request: Request) -> None:
        require_scope(request, WRITE)

    def require_agent_curate(request: Request) -> None:
        require_scope(request, CURATE)

    def require_mcp_auth(request: Request) -> None:
        require_scope(request, None)

    @router.get("/api/v1/agent/search", dependencies=[Depends(require_agent_auth)])
    async def agent_search_get(
        request: Request,
        q: str = "",
        query: Optional[str] = None,
        limit: int = 10,
        category: Optional[str] = None,
        provider: Optional[str] = None,
    ):
        search_q = (query or q or "").strip()
        base_url = str(request.base_url).rstrip("/")
        return await asyncio.to_thread(
            build_agent_search_response,
            db=db,
            planner=planner,
            query=search_q,
            limit=limit,
            category=category,
            provider=provider,
            base_url=base_url,
        )

    @router.post("/api/v1/agent/search", dependencies=[Depends(require_agent_auth)])
    async def agent_search_post(request: Request, payload: AgentSearchRequest):
        base_url = str(request.base_url).rstrip("/")
        return await asyncio.to_thread(
            build_agent_search_response,
            db=db,
            planner=planner,
            query=payload.query.strip(),
            limit=payload.limit,
            category=payload.category,
            provider=payload.provider,
            base_url=base_url,
        )

    @router.get("/api/v1/agent/conversation/{conv_id}", dependencies=[Depends(require_agent_auth)])
    async def agent_get_conversation(request: Request, conv_id: str, max_messages: int = 40):
        base_url = str(request.base_url).rstrip("/")
        res = await asyncio.to_thread(
            build_agent_conversation_response,
            db=db,
            conv_id=conv_id,
            max_messages=max_messages,
            base_url=base_url,
        )
        if not res:
            raise HTTPException(status_code=404, detail=f"Conversazione {conv_id} non trovata")
        return res

    @router.get("/api/v1/agent/context", dependencies=[Depends(require_agent_auth)])
    async def agent_get_context(
        q: Optional[str] = None,
        query: Optional[str] = None,
        categories: Optional[str] = None,
        category: Optional[str] = None,
        blocks: Optional[str] = None,
        include_all_blocks: bool = False,
        max_facts: int = 50,
        max_decisions: int = 20,
        format: str = "json",
    ):
        search_query = (query or q or "").strip() or None
        cat_filter = categories or category
        ctx = await asyncio.to_thread(
            db.build_agent_context,
            query=search_query,
            categories=cat_filter,
            max_facts=max_facts,
            max_decisions=max_decisions,
            blocks=blocks,
            include_all_blocks=include_all_blocks,
        )
        if format.lower() in ("markdown", "text", "md"):
            return Response(content=ctx["context_markdown"], media_type="text/markdown")
        return ctx

    @router.post("/api/v1/agent/context", dependencies=[Depends(require_agent_auth)])
    async def agent_post_context(payload: AgentContextRequest):
        search_query = (payload.query or payload.q or "").strip() or None
        cat_filter = payload.categories or payload.category
        ctx = await asyncio.to_thread(
            db.build_agent_context,
            query=search_query,
            categories=cat_filter,
            max_facts=payload.max_facts,
            max_decisions=payload.max_decisions,
            blocks=payload.blocks,
            include_all_blocks=payload.include_all_blocks,
        )
        if payload.format.lower() in ("markdown", "text", "md"):
            return Response(content=ctx["context_markdown"], media_type="text/markdown")
        return ctx

    @router.post("/api/v1/agent/check_conflict", dependencies=[Depends(require_agent_auth)])
    def agent_check_conflict(payload: AgentCheckConflictRequest):
        cat = payload.category or guess_category(payload.subject, db=db)
        report = detect_contradiction(
            db=db,
            subject=payload.subject,
            predicate=payload.predicate,
            object_value=payload.object_value,
            statement_type="FACT" if payload.record_type.lower() == "fact" else "CLAIM",
            entity_category=cat,
        )
        return {"status": "success", "report": report}

    @router.post("/api/v1/agent/remember", dependencies=[Depends(require_agent_write)])
    def agent_remember(payload: AgentRememberRequest, request: Request):
        try:
            return remember(db, payload, trusted=trusted_write_authorized(request))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/v1/agent/ask", dependencies=[Depends(require_agent_auth)])
    async def agent_ask(payload: AgentQueryRequest):
        return await asyncio.to_thread(planner.route_query, payload.query, mode=payload.mode, lang=payload.lang)

    @router.get("/api/v1/agent/graph/{entity}", dependencies=[Depends(require_agent_auth)])
    async def agent_get_graph(entity: str, depth: int = 1, include_historical: bool = False):
        res = await asyncio.to_thread(
            db.get_entity_graph, entity, depth=depth, include_historical=include_historical
        )
        if not res.get("root"):
            raise HTTPException(status_code=404, detail=f"Entità '{entity}' non trovata nel Knowledge Graph.")
        return res

    @router.post("/api/v1/agent/forget", dependencies=[Depends(require_agent_curate)])
    def agent_forget(payload: AgentForgetRequest):
        try:
            res = db.forget_statement(
                statement_id=payload.statement_id,
                subject=payload.subject,
                predicate=payload.predicate,
                object_value=payload.object_value,
                reason=payload.reason,
                allow_trusted_invalidation=True,
                reviewer="authorized_agent",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if res["status"] == "not_found":
            raise HTTPException(status_code=404, detail=res["message"])
        if res["status"] == "ambiguous":
            return JSONResponse(status_code=409, content=res)
        return res

    @router.post("/api/v1/agent/relation", dependencies=[Depends(require_agent_write)])
    def agent_create_relation(payload: AgentRelationRequest, request: Request):
        from_ent = payload.from_entity.strip()
        to_ent = payload.to_entity.strip()
        if not from_ent or not to_ent or from_ent.lower() == to_ent.lower():
            raise HTTPException(status_code=400, detail="from_entity e to_entity devono essere entità distinte e non vuote")
        f_cat = guess_category(from_ent, db=db)
        t_cat = guess_category(to_ent, db=db)
        f_id = db.upsert_entity(from_ent, f_cat)
        t_id = db.upsert_entity(to_ent, t_cat)
        from engramvault.db.models import RelationRecord
        state = "AUTHORIZED_AGENT" if trusted_write_authorized(request) else "PENDING"
        rel_rec = RelationRecord(
            id=str(uuid.uuid4()),
            from_entity_id=f_id,
            to_entity_id=t_id,
            relation_type=payload.relation_type.strip(),
        )
        rel_id = db.insert_relation(rel_rec, verification_status=state, author="agent")
        return {
            "status": "success",
            "id": rel_id,
            "from_entity": from_ent,
            "relation_type": payload.relation_type,
            "to_entity": to_ent,
            "verification_status": state,
        }

    @router.get("/mcp", dependencies=[Depends(require_mcp_auth)])
    async def mcp_info_or_sse(request: Request):
        principal = request.app.state.security_mgr.agent_principal(request)
        if principal is None:
            raise HTTPException(status_code=401, detail="Valid agent credential required")
        tools = [tool for tool in MCP_TOOLS_SCHEMA if principal.allows(tool_scope(tool["name"]))]
        accept = request.headers.get("accept", "")
        base_url = str(request.base_url).rstrip("/")
        if "text/event-stream" in accept:
            # Per MCP Streamable HTTP spec, servers that do not emit server-initiated
            # notifications on a standalone GET SSE stream MUST return 405 Method Not Allowed.
            return Response(status_code=405, headers={"Allow": "POST"})
        return {
            "status": "online",
            "protocol": "MCP (Model Context Protocol)",
            "server": MCP_SERVER_INFO,
            "serverInfo": MCP_SERVER_INFO,
            "tools_count": len(tools),
            "transport": "Streamable HTTP (POST /mcp) & stdio (python -m engramvault.mcp_server)",
            "endpoint": f"{base_url}/mcp",
            "agent_rest_api": {
                "context": f"{base_url}/api/v1/agent/context",
                "search": f"{base_url}/api/v1/agent/search?q=<query>",
                "conversation": f"{base_url}/api/v1/agent/conversation/<id>",
                "remember": f"{base_url}/api/v1/agent/remember",
                "ask": f"{base_url}/api/v1/agent/ask",
            },
            "tools": tools,
        }

    @router.get("/mcp/sse", dependencies=[Depends(require_mcp_auth)])
    async def mcp_sse_endpoint(request: Request):
        base_url = str(request.base_url).rstrip("/")
        sse_body = f"event: endpoint\ndata: {base_url}/mcp\n\n"
        return Response(content=sse_body, media_type="text/event-stream")

    @router.post("/mcp", dependencies=[Depends(require_mcp_auth)])
    async def mcp_jsonrpc_endpoint(request: Request):
        base_url = str(request.base_url).rstrip("/")
        try:
            body = await request.json()
        except Exception as exc:
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}},
            )

        principal = request.app.state.security_mgr.agent_principal(request)
        if principal is None:
            raise HTTPException(status_code=401, detail="Valid agent credential required")
        if isinstance(body, list):
            responses = []
            for req_item in body:
                res = await asyncio.to_thread(handle_mcp_jsonrpc, req_item, db=db, planner=planner, base_url=base_url, trusted_write=trusted_write_authorized(request), scopes=principal.scopes)
                if res is not None:
                    responses.append(res)
            if not responses:
                return Response(status_code=202)
            resp_payload: Any = responses
        else:
            rpc_body: dict[str, Any] = body if isinstance(body, dict) else {}
            resp_payload = await asyncio.to_thread(handle_mcp_jsonrpc, rpc_body, db=db, planner=planner, base_url=base_url, trusted_write=trusted_write_authorized(request), scopes=principal.scopes)
            if resp_payload is None:
                return Response(status_code=202)

        accept = request.headers.get("accept", "")
        if "text/event-stream" in accept and "application/json" not in accept:
            sse_data = f"event: message\ndata: {json.dumps(resp_payload, ensure_ascii=False)}\n\n"
            return Response(content=sse_data, media_type="text/event-stream")

        return JSONResponse(content=resp_payload)

    return router
