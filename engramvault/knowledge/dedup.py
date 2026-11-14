"""Semantic deduplication for Knowledge Layer (FACT, CLAIM, DECISION)."""

import re
from typing import Any, Dict, List, Optional

from engramvault.config import DEDUP_THRESHOLD
from engramvault.search.embeddings import EmbeddingEngine

_DIGIT_TOKEN_RE = re.compile(r"\b(?=[a-z0-9._-]*\d)[a-z0-9._-]+\b")
_SHARED_EMBEDDER: Optional[EmbeddingEngine] = None


def _get_embedder(embedder: Optional[EmbeddingEngine] = None) -> EmbeddingEngine:
    global _SHARED_EMBEDDER
    if embedder is not None:
        return embedder
    if _SHARED_EMBEDDER is None:
        _SHARED_EMBEDDER = EmbeddingEngine()
    return _SHARED_EMBEDDER


def _extract_digit_tokens(text: str) -> set[str]:
    """Extracts alphanumeric tokens containing digits (e.g. n100, v2.0, 192.168.1.220)."""
    return set(_DIGIT_TOKEN_RE.findall((text or "").lower()))


def _has_conflicting_identifiers(text_a: str, text_b: str) -> bool:
    """Prevents false-positive deduplication when model numbers, IPs, or versions differ."""
    toks_a = _extract_digit_tokens(text_a)
    toks_b = _extract_digit_tokens(text_b)
    if toks_a and toks_b and toks_a != toks_b:
        return True
    return False


def _no_duplicate() -> Dict[str, Any]:
    return {
        "is_duplicate": False,
        "existing_id": None,
        "existing_record": None,
        "similarity": 0.0,
        "match_type": "none",
    }


def _find_best_semantic_match(
    incoming_text: str,
    candidates: List[Dict[str, Any]],
    candidate_text_fn: Any,
    threshold: float,
    embedder: Optional[EmbeddingEngine] = None,
) -> Dict[str, Any]:
    if not candidates or threshold <= 0.0:
        return _no_duplicate()

    eng = _get_embedder(embedder)
    incoming_vec = eng.embed_text(incoming_text)

    best_score = -1.0
    best_record: Optional[Dict[str, Any]] = None

    for cand in candidates:
        cand_text = candidate_text_fn(cand)
        if not cand_text or _has_conflicting_identifiers(incoming_text, cand_text):
            continue
        cand_vec = eng.embed_text(cand_text)
        score = EmbeddingEngine.cosine_similarity(incoming_vec, cand_vec)
        if score > best_score:
            best_score = score
            best_record = cand

    if best_record is not None and best_score >= threshold:
        return {
            "is_duplicate": True,
            "existing_id": best_record.get("id"),
            "existing_record": best_record,
            "similarity": round(float(best_score), 4),
            "match_type": "semantic",
        }
    return _no_duplicate()


def find_duplicate_statement(
    db: Any,
    subject: str,
    predicate: str,
    object_value: str,
    statement_type: str = "FACT",
    threshold: Optional[float] = None,
    embedder: Optional[EmbeddingEngine] = None,
) -> Dict[str, Any]:
    """Checks if an active statement (FACT/CLAIM) is an exact or semantic duplicate."""
    eff_threshold = DEDUP_THRESHOLD if threshold is None else float(threshold)
    if eff_threshold <= 0.0:
        return _no_duplicate()

    clean_subj = (subject or "").strip()
    clean_pred = (predicate or "").strip()
    clean_obj = (object_value or "").strip()
    if not clean_subj or not clean_obj:
        return _no_duplicate()

    norm_subj = clean_subj.lower()
    norm_pred = clean_pred.lower()
    norm_obj = clean_obj.lower()

    active = db.get_statements(statement_type=statement_type, is_current=1, limit=500)
    for row in active:
        if (
            (row.get("subject") or "").strip().lower() == norm_subj
            and (row.get("predicate") or "").strip().lower() == norm_pred
            and (row.get("object") or "").strip().lower() == norm_obj
        ):
            return {
                "is_duplicate": True,
                "existing_id": row.get("id"),
                "existing_record": row,
                "similarity": 1.0,
                "match_type": "exact",
            }

    incoming_text = f"{clean_subj} {clean_pred} {clean_obj}"
    eng = _get_embedder(embedder)
    incoming_vec = eng.embed_text(incoming_text)
    incoming_obj_vec: Optional[List[float]] = None

    best_score = -1.0
    best_record: Optional[Dict[str, Any]] = None

    for row in active:
        r_subj = (row.get("subject") or "").strip()
        r_pred = (row.get("predicate") or "").strip()
        r_obj = (row.get("object") or "").strip()
        cand_text = f"{r_subj} {r_pred} {r_obj}"
        if not r_obj or _has_conflicting_identifiers(incoming_text, cand_text):
            continue

        # When subject and predicate are identical, compare only the object values
        # so the shared prefix doesn't mask an actual state/value change (e.g. operativo vs dismesso).
        if r_subj.lower() == norm_subj and r_pred.lower() == norm_pred:
            if incoming_obj_vec is None:
                incoming_obj_vec = eng.embed_text(clean_obj)
            score = EmbeddingEngine.cosine_similarity(incoming_obj_vec, eng.embed_text(r_obj))
        else:
            score = EmbeddingEngine.cosine_similarity(incoming_vec, eng.embed_text(cand_text))

        if score > best_score:
            best_score = score
            best_record = row

    if best_record is not None and best_score >= eff_threshold:
        return {
            "is_duplicate": True,
            "existing_id": best_record.get("id"),
            "existing_record": best_record,
            "similarity": round(float(best_score), 4),
            "match_type": "semantic",
        }
    return _no_duplicate()


def find_duplicate_decision(
    db: Any,
    topic: str,
    decision_text: str,
    status: str = "ADOPTED",
    threshold: Optional[float] = None,
    embedder: Optional[EmbeddingEngine] = None,
) -> Dict[str, Any]:
    """Checks if a decision is an exact or semantic duplicate of an existing decision."""
    eff_threshold = DEDUP_THRESHOLD if threshold is None else float(threshold)
    if eff_threshold <= 0.0:
        return _no_duplicate()

    clean_topic = (topic or "").strip()
    clean_text = (decision_text or "").strip()
    clean_status = (status or "ADOPTED").strip().upper()
    if not clean_topic or not clean_text:
        return _no_duplicate()

    norm_topic = clean_topic.lower()
    norm_text = clean_text.lower()

    existing = db.get_decisions(limit=300)
    same_status = [d for d in existing if (d.get("status") or "").strip().upper() == clean_status]
    for row in same_status:
        if (
            (row.get("topic") or "").strip().lower() == norm_topic
            and (row.get("decision_text") or "").strip().lower() == norm_text
        ):
            return {
                "is_duplicate": True,
                "existing_id": row.get("id"),
                "existing_record": row,
                "similarity": 1.0,
                "match_type": "exact",
            }

    incoming_text = f"{clean_topic} {clean_text}"
    return _find_best_semantic_match(
        incoming_text=incoming_text,
        candidates=same_status,
        candidate_text_fn=lambda d: f"{d.get('topic', '')} {d.get('decision_text', '')}",
        threshold=eff_threshold,
        embedder=embedder,
    )
