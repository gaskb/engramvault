"""
Curation, Ingestion, Seed & Knowledge Enrichment Routes (Issue #26 / Q-01, S-05, R-05).
"""

import asyncio
import logging
import sqlite3
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Literal, Optional
from fastapi import Request

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from engramvault.config import MAX_UPLOAD_MB
from engramvault.db.engine import Database, utc_now_iso
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.ingest.pipeline import ingest_source
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.enricher import KnowledgeEnricher
from engramvault.knowledge.extractor import KnowledgeExtractor, guess_category
from engramvault.seed.seed_data import seed_database
from engramvault.web.routes.security import require_mutation_auth
from engramvault.security.auth import COOKIE_NAME

logger = logging.getLogger("engramvault.curation")

ALLOWED_UPLOAD_EXTENSIONS = {".json", ".jsonl", ".zip", ".md", ".markdown", ".txt"}


class CreateStatementRequest(BaseModel):
    subject: str = Field(..., min_length=1, max_length=512)
    predicate: str = Field(..., min_length=1, max_length=256)
    object: str = Field(..., min_length=1, max_length=4000)
    statement_type: Literal["FACT", "CLAIM", "DECISION"] = Field(default="FACT")
    notes: Optional[str] = Field(default=None, max_length=2000)
    entity_category: Optional[str] = Field(default=None, max_length=128)


class CheckConflictRequest(BaseModel):
    subject: str = Field(..., min_length=1, max_length=512)
    predicate: str = Field(..., min_length=1, max_length=256)
    object: str = Field(..., min_length=1, max_length=4000)
    statement_type: Literal["FACT", "CLAIM", "DECISION"] = Field(default="CLAIM")
    entity_category: Optional[str] = Field(default=None, max_length=128)


class UpdateStatementRequest(BaseModel):
    statement_type: Optional[Literal["FACT", "CLAIM", "DECISION"]] = None
    is_current: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=2000)
    conflict_json: Optional[str] = None


class CreateDecisionRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=512)
    decision_text: str = Field(..., min_length=1, max_length=4000)
    status: Literal["ADOPTED", "EVALUATING", "SUPERSEDED", "ABANDONED"] = Field(default="ADOPTED")
    decided_at: Optional[str] = Field(default=None, max_length=64)


class UpdateDecisionRequest(BaseModel):
    status: Optional[Literal["ADOPTED", "EVALUATING", "SUPERSEDED", "ABANDONED"]] = None
    decision_text: Optional[str] = Field(default=None, max_length=4000)


class UpdateEntityRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=512)
    category: Optional[str] = Field(default=None, max_length=128)


class CreateRelationRequest(BaseModel):
    from_entity: str = Field(..., min_length=1, max_length=512)
    to_entity: str = Field(..., min_length=1, max_length=512)
    relation_type: str = Field(default="relates_to", max_length=128)


class EnrichStartRequest(BaseModel):
    limit: Optional[int] = None
    rebuild: bool = False
    wipe_all: bool = False
    delay: float = 0.0


class BackupTriggerRequest(BaseModel):
    keep: int = Field(default=7, ge=1, le=100)


class MergeEntitiesRequest(BaseModel):
    source_id: str = Field(..., min_length=1, max_length=256)
    target_id: str = Field(..., min_length=1, max_length=256)


class ReviewItemRequest(BaseModel):
    kind: Literal["statement", "decision"]
    id: str = Field(min_length=1, max_length=128)
    value: Optional[str] = Field(default=None, max_length=4000)


class ReviewActionRequest(BaseModel):
    action: Literal["confirm", "reject", "edit", "archive"]
    items: list[ReviewItemRequest] = Field(min_length=1, max_length=100)


class ResolveConflictRequest(BaseModel):
    statement_id: str = Field(min_length=1, max_length=128)
    conflicting_id: Optional[str] = Field(default=None, max_length=128)
    choice: Literal["keep_new", "keep_existing", "keep_both", "reject_both"]


def is_curator(request: Request) -> bool:
    from engramvault.security.credentials import CURATE
    return request.app.state.security_mgr.has_scope(request, CURATE)


def require_curator(request: Request) -> None:
    require_mutation_auth(request)
    if not is_curator(request):
        raise HTTPException(status_code=403, detail="A curator credential or authenticated Web session is required")


def build_curation_router(db: Database, enricher: KnowledgeEnricher) -> APIRouter:  # noqa: C901 (FastAPI router factory)
    router = APIRouter()

    @router.get("/api/entities")
    def get_entities(category: Optional[str] = None):
        return db.get_entities_with_statements(category=category)

    @router.get("/api/categories")
    def get_categories():
        return db.get_entity_categories()

    @router.get("/api/decisions")
    def get_decisions(
        status: Optional[str] = None,
        q: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = 50,
        offset: int = 0,
    ):
        search_q = (query or q or "").strip() or None
        eff_limit = None if limit is not None and limit <= 0 else limit
        return db.get_decisions(status=status, query=search_q, limit=eff_limit, offset=offset)

    @router.get("/api/timeline")
    def get_timeline(
        subject: Optional[str] = None,
        q: Optional[str] = None,
        query: Optional[str] = None,
        limit: Optional[int] = 50,
        offset: int = 0,
    ):
        search_q = (query or q or subject or "").strip() or None
        eff_limit = None if limit is not None and limit <= 0 else limit
        return db.get_timeline(subject=search_q, query=search_q, limit=eff_limit, offset=offset)

    @router.post("/api/seed", dependencies=[Depends(require_mutation_auth)])
    def seed_data(request: Request):
        count = seed_database(db, trusted_source=is_curator(request))
        return {"status": "success", "seeded_count": count, "seeded_conversations": count, "stats": db.get_stats()}

    @router.post("/api/ingest", dependencies=[Depends(require_mutation_auth)])
    async def ingest_file(
        request: Request,
        file: UploadFile = File(...),
        provider: str = Form("auto"),
    ):
        raw_filename = file.filename or "upload.json"
        raw_suffix = Path(raw_filename).suffix.lower()
        if raw_suffix not in ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Formato file non supportato ('{raw_suffix}'). Formati ammessi: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}",
            )

        max_bytes = MAX_UPLOAD_MB * 1024 * 1024
        total_bytes = 0
        # Preserve sanitized original basename inside an isolated temp dir (#73)
        import re as _re
        safe_basename = _re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_filename).name).strip("._")
        if not safe_basename or not safe_basename.lower().endswith(raw_suffix):
            safe_basename = f"upload{raw_suffix}"

        tmp_dir = Path(tempfile.mkdtemp(prefix="engramvault_upload_"))
        tmp_path = tmp_dir / safe_basename
        try:
            with open(tmp_path, "wb") as tmp:
                while True:
                    chunk = await file.read(64 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Dimensione file oltre il limite consentito ({MAX_UPLOAD_MB} MB).",
                        )
                    tmp.write(chunk)
                tmp.flush()

            # Let ingest_source apply #65 (skip regex when LLM configured; keep offline heuristics PENDING)
            summary = await asyncio.to_thread(
                ingest_source,
                tmp_path,
                db,
                provider=provider,
                append_only=not is_curator(request),
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        return {
            "status": "success",
            "filename": file.filename,
            **summary,
            "stats": db.get_stats(),
        }

    @router.post("/api/statements/check-conflict")
    def check_statement_conflict(payload: CheckConflictRequest):
        cat = payload.entity_category or guess_category(payload.subject)
        report = detect_contradiction(
            db=db,
            subject=payload.subject,
            predicate=payload.predicate,
            object_value=payload.object,
            statement_type=payload.statement_type.upper(),
            entity_category=cat,
        )
        return {"status": "success", "report": report}

    @router.post("/api/statements", dependencies=[Depends(require_mutation_auth)])
    def create_statement(payload: CreateStatementRequest, request: Request):
        curator = is_curator(request)
        cat = payload.entity_category or guess_category(payload.subject)
        ent_id = db.upsert_entity(payload.subject, cat)
        now_iso = utc_now_iso()

        # Contradiction Detection check
        conflict = detect_contradiction(
            db=db,
            subject=payload.subject,
            predicate=payload.predicate,
            object_value=payload.object,
            statement_type=payload.statement_type.upper(),
            entity_category=cat,
        )
        import json
        conflict_json = json.dumps(conflict, ensure_ascii=False) if conflict.get("has_conflict") else None

        stmt = StatementRecord(
            id=str(uuid.uuid4()),
            entity_id=ent_id,
            statement_type=payload.statement_type.upper(),
            subject=payload.subject.strip(),
            predicate=payload.predicate.strip(),
            object=payload.object.strip(),
            author="user" if curator else "agent",
            verification_status="DISPUTED" if conflict_json else (None if curator else "PENDING"),
            confidence=1.0,
            valid_from=now_iso,
            is_current=1,
            notes=payload.notes or "Inserito manualmente dall'utente",
            conflict_json=conflict_json,
        )
        stmt_id = db.insert_statement(stmt)
        return {
            "status": "success",
            "statement_id": stmt_id,
            "conflict": conflict,
            "stats": db.get_stats(),
        }

    @router.patch("/api/statements/{stmt_id}", dependencies=[Depends(require_mutation_auth)])
    def update_statement(stmt_id: str, payload: UpdateStatementRequest, request: Request):
        require_curator(request)
        reactivate_verified = False
        if payload.is_current == 1:
            with db.get_connection() as conn:
                row = conn.execute("SELECT verification_status FROM statements WHERE id=?", (stmt_id,)).fetchone()
                reactivate_verified = bool(row and row[0] in ("USER_CONFIRMED", "SOURCE_VERIFIED", "AUTHORIZED_AGENT"))
        if payload.statement_type == "FACT" or reactivate_verified:
            if payload.is_current == 0 or payload.statement_type == "CLAIM":
                raise HTTPException(status_code=400, detail="Confirm and archive/demote are separate actions")
            try:
                db.verification.review("statement", stmt_id, "confirm")
            except LookupError as exc:
                raise HTTPException(status_code=404, detail="Statement not found") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if payload.notes is None and payload.conflict_json is None:
                return {"status": "success", "statement_id": stmt_id}
            # The confirmation already applied the type/current transition atomically.
            payload.statement_type = None
            payload.is_current = None
        ok = db.update_statement(
            stmt_id=stmt_id,
            statement_type=payload.statement_type.upper() if payload.statement_type else None,
            is_current=payload.is_current,
            notes=payload.notes,
            conflict_json=payload.conflict_json,
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Statement non trovato o nessuna modifica")
        return {"status": "success", "statement_id": stmt_id}

    @router.delete("/api/statements/{stmt_id}", dependencies=[Depends(require_mutation_auth)])
    def delete_statement(stmt_id: str, request: Request):
        require_curator(request)
        ok = db.delete_statement(stmt_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Statement non trovato")
        return {"status": "success", "deleted_id": stmt_id, "stats": db.get_stats()}

    @router.post("/api/decisions", dependencies=[Depends(require_mutation_auth)])
    def create_decision(payload: CreateDecisionRequest, request: Request):
        curator = is_curator(request)
        status_val = payload.status.upper()
        if status_val not in ("EVALUATING", "ADOPTED", "ABANDONED", "SUPERSEDED"):
            status_val = "ADOPTED"
        dec = DecisionRecord(
            id=str(uuid.uuid4()),
            topic=payload.topic.strip(),
            decision_text=payload.decision_text.strip(),
            status=status_val,
            author="user" if curator else "agent",
            decided_at=payload.decided_at or utc_now_iso(),
        )
        dec_id = db.insert_decision(dec)
        return {"status": "success", "decision_id": dec_id, "stats": db.get_stats()}

    @router.patch("/api/decisions/{dec_id}", dependencies=[Depends(require_mutation_auth)])
    def update_decision(dec_id: str, payload: UpdateDecisionRequest, request: Request):
        require_curator(request)
        status_val = payload.status.upper() if payload.status else None
        ok = db.update_decision(
            dec_id=dec_id,
            status=status_val,
            decision_text=payload.decision_text,
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Decisione non trovata")
        return {"status": "success", "decision_id": dec_id}

    @router.delete("/api/decisions/{dec_id}", dependencies=[Depends(require_mutation_auth)])
    def delete_decision(dec_id: str, request: Request):
        require_curator(request)
        ok = db.delete_decision(dec_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Decisione non trovata")
        return {"status": "success", "deleted_id": dec_id, "stats": db.get_stats()}

    @router.patch("/api/entities/{entity_id}", dependencies=[Depends(require_mutation_auth)])
    def update_entity(entity_id: str, payload: UpdateEntityRequest, request: Request):
        require_curator(request)
        try:
            ok = db.update_entity(
                entity_id=entity_id,
                name=payload.name,
                category=payload.category,
            )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=404, detail="Entità non trovata")
        return {"status": "success", "entity_id": entity_id}

    @router.delete("/api/entities/{entity_id}", dependencies=[Depends(require_mutation_auth)])
    def delete_entity(entity_id: str, request: Request):
        require_curator(request)
        ok = db.delete_entity(entity_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Entità non trovata")
        return {"status": "success", "deleted_id": entity_id, "stats": db.get_stats()}

    # --- Knowledge Graph Relations Endpoints (Issue #30) ---

    @router.get("/api/relations")
    def list_relations(
        entity_id: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ):
        return db.get_relations(entity_id=entity_id, relation_type=relation_type, limit=limit, offset=offset)

    @router.post("/api/relations", dependencies=[Depends(require_mutation_auth)])
    def create_relation(payload: CreateRelationRequest):
        from_ent = payload.from_entity.strip()
        to_ent = payload.to_entity.strip()
        if not from_ent or not to_ent or from_ent.lower() == to_ent.lower():
            raise HTTPException(status_code=400, detail="from_entity e to_entity devono essere diverse e non vuote")
        f_cat = guess_category(from_ent)
        t_cat = guess_category(to_ent)
        f_id = db.upsert_entity(from_ent, f_cat)
        t_id = db.upsert_entity(to_ent, t_cat)
        from engramvault.db.models import RelationRecord

        rel_rec = RelationRecord(
            id=str(uuid.uuid4()),
            from_entity_id=f_id,
            to_entity_id=t_id,
            relation_type=payload.relation_type.strip(),
        )
        rel_id = db.insert_relation(rel_rec)
        return {"status": "success", "relation_id": rel_id}

    @router.delete("/api/relations/{rel_id}", dependencies=[Depends(require_mutation_auth)])
    def delete_relation(rel_id: str, request: Request):
        require_curator(request)
        ok = db.delete_relation(rel_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Relazione non trovata")
        return {"status": "success", "deleted_id": rel_id, "stats": db.get_stats()}

    # --- Batch Enrichment API Endpoints (Issue #7) ---

    @router.get("/api/enrich/status")
    def get_enrich_status():
        return enricher.get_status()

    @router.post("/api/enrich/start", dependencies=[Depends(require_mutation_auth)])
    def start_enrichment(payload: EnrichStartRequest, request: Request):
        eff_rebuild = bool(payload.rebuild or payload.wipe_all)
        if eff_rebuild:
            require_curator(request)
        if enricher.is_running:
            return {"status": "already_running", "enrich_status": get_enrich_status()}
        enricher.start_background(
            limit=payload.limit,
            rebuild=eff_rebuild,
            delay=payload.delay,
            wipe_all=payload.wipe_all,
        )
        return {"status": "started", "enrich_status": get_enrich_status()}

    @router.post("/api/enrich/stop", dependencies=[Depends(require_mutation_auth)])
    def stop_enrichment():
        enricher.stop()
        return {"status": "stopped", "enrich_status": get_enrich_status()}

    # --- Entity Merge & Duplicate Resolution (Issue #17) ---

    @router.get("/api/curation/entities/duplicates")
    async def list_duplicate_entities(category: Optional[str] = None, limit: int = 50):
        dups = await asyncio.to_thread(db.find_duplicate_entities, category=category, limit=limit)
        return {"status": "success", "count": len(dups), "duplicates": dups}

    @router.post("/api/curation/entities/merge", dependencies=[Depends(require_curator)])
    async def merge_entities_endpoint(payload: MergeEntitiesRequest):
        try:
            res = await asyncio.to_thread(db.merge_entities, payload.source_id, payload.target_id)
            return res
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except LookupError as le:
            raise HTTPException(status_code=404, detail=str(le))

    # --- Periodic Curation Review Queue (Issue #26) ---

    @router.get("/api/curation/review-queue", dependencies=[Depends(require_mutation_auth)])
    async def get_curation_review_queue_endpoint(
        item_type: Optional[str] = None,
        stale_days: int = 30,
        confidence_threshold: float = 0.7,
        limit: int = 50,
        offset: int = 0,
        q: Optional[str] = None,
        include_assistant_claims: bool = False,
        author: Optional[str] = None,
    ):
        allowed_types = (None, "", "all", "conflict", "stale_decision", "low_confidence", "pending_verification")
        if item_type not in allowed_types:
            raise HTTPException(
                status_code=400,
                detail="item_type non valido. Valori ammessi: conflict, stale_decision, low_confidence, pending_verification, all",
            )
        return await asyncio.to_thread(
            db.get_curation_review_queue,
            item_type=item_type,
            stale_days=stale_days,
            confidence_threshold=confidence_threshold,
            limit=limit,
            offset=offset,
            q=q,
            include_assistant_claims=include_assistant_claims,
            author=author,
        )

    @router.post("/api/curation/review/resolve-conflict", dependencies=[Depends(require_curator)])
    def resolve_review_conflict(payload: ResolveConflictRequest):
        try:
            result = db.verification.resolve_conflict(
                statement_id=payload.statement_id,
                choice=payload.choice,
                conflicting_id=payload.conflicting_id,
                reviewer="user",
            )
            return {"status": "success", **result}
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @router.post("/api/curation/review", dependencies=[Depends(require_curator)])
    def review_knowledge(payload: ReviewActionRequest):
        results = []
        for item in payload.items:
            try:
                result = db.verification.review(item.kind, item.id, payload.action, value=item.value)
                results.append({**result, "kind": item.kind, "success": True})
            except (ValueError, LookupError) as exc:
                results.append({"id": item.id, "kind": item.kind, "success": False, "error": str(exc)})
            except sqlite3.Error:
                logger.exception("Review transaction failed for %s", item.kind)
                results.append({"id": item.id, "kind": item.kind, "success": False, "error": "Review failed; retry the item"})
        return {"status": "success" if all(item["success"] for item in results) else "partial", "items": results}

    # --- Atomic Online Backup Endpoints (Issue #16) ---

    @router.post("/api/admin/backup", dependencies=[Depends(require_mutation_auth)])
    async def create_online_backup(payload: Optional[BackupTriggerRequest] = None):
        keep_count = payload.keep if payload is not None else 7
        try:
            res = await asyncio.to_thread(db.backup_to, keep=keep_count)
            return res
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    @router.get("/api/admin/backups", dependencies=[Depends(require_mutation_auth)])
    async def list_online_backups():
        backups = await asyncio.to_thread(db.list_backups)
        return {"status": "success", "count": len(backups), "backups": backups}

    return router
