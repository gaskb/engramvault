"""REST CRUD routes for Core Memory Blocks (/api/memory-blocks, #37)."""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from engramvault.db.engine import Database
from engramvault.db.repositories.memory_blocks import BlockBudgetExceededError, _UNSET
from engramvault.web.routes.security import require_mutation_auth


class CreateMemoryBlockRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=160)
    content: str = Field(default="")
    max_chars: int = Field(default=2000, ge=100, le=50000)
    category: Optional[str] = Field(default=None, max_length=128)
    is_active: bool = Field(default=True)


class UpdateMemoryBlockRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    content: Optional[str] = Field(default=None)
    max_chars: Optional[int] = Field(default=None, ge=100, le=50000)
    category: Optional[str] = Field(default=None, max_length=128)
    is_active: Optional[bool] = Field(default=None)
    operation: Literal["replace", "append"] = Field(default="replace")


def build_memory_blocks_router(db: Database) -> APIRouter:
    router = APIRouter()

    @router.get("/api/memory-blocks")
    def list_memory_blocks(include_inactive: bool = False):
        return db.list_memory_blocks(include_inactive=include_inactive)

    @router.get("/api/memory-blocks/{label}")
    def get_memory_block(label: str):
        block = db.get_memory_block(label)
        if not block:
            raise HTTPException(status_code=404, detail=f"Memory block '{label}' not found")
        return block

    @router.get("/api/memory-blocks/{label}/draft-updates")
    def draft_memory_block_updates(label: str, limit: int = 20, since: Optional[str] = None):
        try:
            return db.draft_memory_block_updates(label=label, limit=limit, since=since)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/api/memory-blocks", status_code=201, dependencies=[Depends(require_mutation_auth)])
    def create_memory_block(payload: CreateMemoryBlockRequest):
        try:
            return db.create_memory_block(
                label=payload.label,
                title=payload.title,
                content=payload.content,
                max_chars=payload.max_chars,
                category=payload.category,
                is_active=payload.is_active,
            )
        except BlockBudgetExceededError as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": str(exc),
                    "used_chars": exc.used_chars,
                    "max_chars": exc.max_chars,
                },
            ) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/api/memory-blocks/{label}", dependencies=[Depends(require_mutation_auth)])
    def update_memory_block(label: str, payload: UpdateMemoryBlockRequest, request: Request):
        fields_set = payload.model_fields_set
        principal = request.app.state.security_mgr.web_principal(request)
        reviewer = (
            "user"
            if (principal and principal.kind in ("session", "legacy_session", "open"))
            else "authorized_agent"
        )
        try:
            return db.update_memory_block(
                label=label,
                content=payload.content if "content" in fields_set else None,
                title=payload.title if "title" in fields_set else None,
                max_chars=payload.max_chars if "max_chars" in fields_set else None,
                category=payload.category if "category" in fields_set else _UNSET,
                is_active=payload.is_active if "is_active" in fields_set else None,
                operation=payload.operation,
                reviewer=reviewer,
            )
        except BlockBudgetExceededError as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": str(exc),
                    "used_chars": exc.used_chars,
                    "max_chars": exc.max_chars,
                },
            ) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/api/memory-blocks/{label}", dependencies=[Depends(require_mutation_auth)])
    def delete_memory_block(label: str):
        if not db.delete_memory_block(label):
            raise HTTPException(status_code=404, detail=f"Memory block '{label}' not found")
        return {"status": "deleted", "label": label}

    return router
