"""Two-stage SQL/FTS5 + semantic deduplication for Knowledge Layer (Issues #11 & #14)."""

import re
from typing import Any, Dict, List, Optional

from engramvault.config import DEDUP_THRESHOLD
from engramvault.knowledge.embeddings import blob_to_vector
from engramvault.search.embeddings import EmbeddingEngine, get_shared_embedding_engine

_DIGIT_TOKEN_RE = re.compile(r"\b(?=[a-z0-9._-]*\d)[a-z0-9._-]+\b")
_STOPWORDS = {
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "a", "da", "in",
    "con", "su", "per", "tra", "fra", "che", "non", "del", "della", "dei", "delle",
    "the", "and", "for", "with", "from", "into", "owned_by_user", "true", "false",
}


def _get_embedder(embedder: Optional[EmbeddingEngine] = None) -> EmbeddingEngine:
    return get_shared_embedding_engine(embedder)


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


def _build_fts_or_expr(text: str, max_terms: int = 8) -> List[str]:
    raw_tokens = re.findall(r"\b[a-zA-Z0-9]{2,}\b", (text or "").lower())
    filtered = [t for t in raw_tokens if t not in _STOPWORDS]
    return list(dict.fromkeys(filtered or raw_tokens))[:max_terms]


def _retrieve_statement_candidates(
    db: Any,
    norm_subj: str,
    norm_pred: str,
    search_text: str,
    statement_type: str,
    max_candidates: int = 25,
    embedder: Optional[EmbeddingEngine] = None,
) -> List[Dict[str, Any]]:
    """
    Retrieves up to `max_candidates` candidate statements across the entire DB using:
    1. Indexed SQL match on `LOWER(subject) = ?`
    2. FTS5 match on `statements_fts` (with LIKE fallback)
    """
    candidates_by_id: Dict[str, Dict[str, Any]] = {}
    terms = _build_fts_or_expr(search_text)

    with db.get_connection() as conn:
        # 1. Exact subject match via idx_stmt_subject_lower
        subj_rows = conn.execute(
            """
            SELECT * FROM statements
            WHERE statement_type = ? AND is_current = 1 AND verification_status <> 'REJECTED' AND LOWER(subject) = ?
            ORDER BY valid_from DESC
            LIMIT 15
            """,
            (statement_type, norm_subj),
        ).fetchall()
        for r in subj_rows:
            candidates_by_id[r["id"]] = dict(r)

        # 2. FTS5 lexical candidate retrieval across the full table
        if terms and len(candidates_by_id) < max_candidates:
            fts_expr = " OR ".join(f'"{t}"*' for t in terms)
            try:
                fts_rows = conn.execute(
                    """
                    SELECT s.*
                    FROM statements_fts f
                    JOIN statements s ON s.id = f.id
                    WHERE statements_fts MATCH ? AND s.statement_type = ? AND s.is_current = 1 AND s.verification_status <> 'REJECTED'
                    ORDER BY bm25(statements_fts) ASC
                    LIMIT ?
                    """,
                    (fts_expr, statement_type, max_candidates),
                ).fetchall()
                for r in fts_rows:
                    if len(candidates_by_id) >= max_candidates:
                        break
                    candidates_by_id.setdefault(r["id"], dict(r))
            except Exception:
                pass

        # 3. Stored vector candidates (catches cross-lingual / synonym duplicates with zero lexical overlap, #64/#71/#84)
        if len(candidates_by_id) < max_candidates:
            try:
                eng = _get_embedder(embedder)
                q_vec = eng.embed_text(search_text)
                space = getattr(q_vec, "space", None)
                if space is not None and not (getattr(q_vec, "degraded", False) and eng.active_backend != "native"):
                    remaining = max_candidates - len(candidates_by_id)
                    vcache = getattr(db, "knowledge_vector_cache", None)
                    ranked = (
                        vcache.top_k_ids(
                            conn,
                            "statements",
                            space.identity,
                            q_vec,
                            limit=remaining,
                            min_sim=-1.0,
                            include_historical=False,
                            statement_type=statement_type,
                            exclude_ids=set(candidates_by_id.keys()),
                        )
                        if vcache is not None
                        else None
                    )
                    if ranked is not None:
                        if ranked:
                            top_ids = [rid for rid, _ in ranked]
                            order_map = {rid: idx for idx, rid in enumerate(top_ids)}
                            ph = ",".join("?" for _ in top_ids)
                            rows = conn.execute(f"SELECT * FROM statements WHERE id IN ({ph})", top_ids).fetchall()
                            ordered_rows = sorted((dict(r) for r in rows), key=lambda r: order_map.get(r["id"], 999999))
                            for rec in ordered_rows:
                                candidates_by_id.setdefault(rec["id"], rec)
                    else:
                        vec_rows = conn.execute(
                            """
                            SELECT * FROM statements
                            WHERE statement_type = ? AND is_current = 1 AND verification_status <> 'REJECTED'
                              AND embedding IS NOT NULL AND embedding_space_id = ?
                            """,
                            (statement_type, space.identity),
                        ).fetchall()
                        scored = []
                        for r in vec_rows:
                            if r["id"] in candidates_by_id:
                                continue
                            r_vec = blob_to_vector(r["embedding"])
                            if r_vec is not None:
                                scored.append((EmbeddingEngine.cosine_similarity(q_vec, r_vec), dict(r)))
                        scored.sort(key=lambda item: item[0], reverse=True)
                        for _, rec in scored[:remaining]:
                            candidates_by_id.setdefault(rec["id"], rec)
            except Exception:
                pass

        # 4. Fallback if nothing matched
        if not candidates_by_id:
            fb_rows = conn.execute(
                """
                SELECT * FROM statements
                WHERE statement_type = ? AND is_current = 1 AND verification_status <> 'REJECTED'
                ORDER BY valid_from DESC
                LIMIT ?
                """,
                (statement_type, max_candidates),
            ).fetchall()
            for r in fb_rows:
                candidates_by_id.setdefault(r["id"], dict(r))

    return list(candidates_by_id.values())[:max_candidates]


def _retrieve_decision_candidates(
    db: Any,
    norm_topic: str,
    search_text: str,
    clean_status: str,
    max_candidates: int = 25,
    embedder: Optional[EmbeddingEngine] = None,
) -> List[Dict[str, Any]]:
    """Retrieves up to `max_candidates` decisions using indexed topic lookup + `decisions_fts`."""
    candidates_by_id: Dict[str, Dict[str, Any]] = {}
    terms = _build_fts_or_expr(search_text)

    with db.get_connection() as conn:
        topic_rows = conn.execute(
            """
            SELECT * FROM decisions
            WHERE UPPER(status) = ? AND verification_status <> 'REJECTED' AND LOWER(topic) = ?
            ORDER BY decided_at DESC
            LIMIT 15
            """,
            (clean_status, norm_topic),
        ).fetchall()
        for r in topic_rows:
            candidates_by_id[r["id"]] = dict(r)

        if terms and len(candidates_by_id) < max_candidates:
            fts_expr = " OR ".join(f'"{t}"*' for t in terms)
            try:
                fts_rows = conn.execute(
                    """
                    SELECT d.*
                    FROM decisions_fts f
                    JOIN decisions d ON d.id = f.id
                    WHERE decisions_fts MATCH ? AND UPPER(d.status) = ? AND d.verification_status <> 'REJECTED'
                    ORDER BY bm25(decisions_fts) ASC
                    LIMIT ?
                    """,
                    (fts_expr, clean_status, max_candidates),
                ).fetchall()
                for r in fts_rows:
                    if len(candidates_by_id) >= max_candidates:
                        break
                    candidates_by_id.setdefault(r["id"], dict(r))
            except Exception:
                pass

        # 3. Stored vector candidates (catches cross-lingual / synonym duplicates with zero lexical overlap, #64/#71/#84)
        if len(candidates_by_id) < max_candidates:
            try:
                eng = _get_embedder(embedder)
                q_vec = eng.embed_text(search_text)
                space = getattr(q_vec, "space", None)
                if space is not None and not (getattr(q_vec, "degraded", False) and eng.active_backend != "native"):
                    remaining = max_candidates - len(candidates_by_id)
                    vcache = getattr(db, "knowledge_vector_cache", None)
                    ranked = (
                        vcache.top_k_ids(
                            conn,
                            "decisions",
                            space.identity,
                            q_vec,
                            limit=remaining,
                            min_sim=-1.0,
                            status=clean_status,
                            exclude_ids=set(candidates_by_id.keys()),
                        )
                        if vcache is not None
                        else None
                    )
                    if ranked is not None:
                        if ranked:
                            top_ids = [rid for rid, _ in ranked]
                            order_map = {rid: idx for idx, rid in enumerate(top_ids)}
                            ph = ",".join("?" for _ in top_ids)
                            rows = conn.execute(f"SELECT * FROM decisions WHERE id IN ({ph})", top_ids).fetchall()
                            ordered_rows = sorted((dict(r) for r in rows), key=lambda r: order_map.get(r["id"], 999999))
                            for rec in ordered_rows:
                                candidates_by_id.setdefault(rec["id"], rec)
                    else:
                        vec_rows = conn.execute(
                            """
                            SELECT * FROM decisions
                            WHERE UPPER(status) = ? AND verification_status <> 'REJECTED'
                              AND embedding IS NOT NULL AND embedding_space_id = ?
                            """,
                            (clean_status, space.identity),
                        ).fetchall()
                        scored = []
                        for r in vec_rows:
                            if r["id"] in candidates_by_id:
                                continue
                            r_vec = blob_to_vector(r["embedding"])
                            if r_vec is not None:
                                scored.append((EmbeddingEngine.cosine_similarity(q_vec, r_vec), dict(r)))
                        scored.sort(key=lambda item: item[0], reverse=True)
                        for _, rec in scored[:remaining]:
                            candidates_by_id.setdefault(rec["id"], rec)
            except Exception:
                pass

        if not candidates_by_id:
            fb_rows = conn.execute(
                """
                SELECT * FROM decisions
                WHERE UPPER(status) = ? AND verification_status <> 'REJECTED'
                ORDER BY decided_at DESC
                LIMIT ?
                """,
                (clean_status, max_candidates),
            ).fetchall()
            for r in fb_rows:
                candidates_by_id.setdefault(r["id"], dict(r))

    return list(candidates_by_id.values())[:max_candidates]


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

    incoming_text = f"{clean_subj} {clean_pred} {clean_obj}"
    candidates = _retrieve_statement_candidates(
        db=db,
        norm_subj=norm_subj,
        norm_pred=norm_pred,
        search_text=f"{clean_subj} {clean_obj}",
        statement_type=statement_type,
        max_candidates=25,
        embedder=embedder,
    )

    # Stage 1: Exact match check (0 embedding calls)
    for row in candidates:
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

    # Stage 2: Semantic cosine similarity on top pre-filtered candidates (<= 25)
    eng = _get_embedder(embedder)
    incoming_vec = eng.embed_text(incoming_text)
    active_space_id = getattr(getattr(incoming_vec, "space", None), "identity", None)
    incoming_obj_vec: Optional[List[float]] = None

    best_score = -1.0
    best_record: Optional[Dict[str, Any]] = None

    for row in candidates:
        r_subj = (row.get("subject") or "").strip()
        r_pred = (row.get("predicate") or "").strip()
        r_obj = (row.get("object") or "").strip()
        cand_text = f"{r_subj} {r_pred} {r_obj}"
        if not r_obj or _has_conflicting_identifiers(incoming_text, cand_text):
            continue

        if r_subj.lower() == norm_subj and r_pred.lower() == norm_pred:
            if incoming_obj_vec is None:
                incoming_obj_vec = eng.embed_text(clean_obj)
            score = EmbeddingEngine.cosine_similarity(incoming_obj_vec, eng.embed_text(r_obj))
        else:
            stored_vec = None
            if (
                active_space_id
                and row.get("embedding") is not None
                and row.get("embedding_space_id") == active_space_id
            ):
                stored_vec = blob_to_vector(row["embedding"])
            cand_vec = stored_vec if stored_vec is not None else eng.embed_text(cand_text)
            score = EmbeddingEngine.cosine_similarity(incoming_vec, cand_vec)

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

    candidates = _retrieve_decision_candidates(
        db=db,
        norm_topic=norm_topic,
        search_text=f"{clean_topic} {clean_text}",
        clean_status=clean_status,
        max_candidates=25,
        embedder=embedder,
    )

    for row in candidates:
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
    eng = _get_embedder(embedder)
    incoming_vec = eng.embed_text(incoming_text)
    active_space_id = getattr(getattr(incoming_vec, "space", None), "identity", None)

    best_score = -1.0
    best_record: Optional[Dict[str, Any]] = None

    for cand in candidates:
        cand_text = f"{cand.get('topic', '')} {cand.get('decision_text', '')}".strip()
        if not cand_text or _has_conflicting_identifiers(incoming_text, cand_text):
            continue
        stored_vec = None
        if (
            active_space_id
            and cand.get("embedding") is not None
            and cand.get("embedding_space_id") == active_space_id
        ):
            stored_vec = blob_to_vector(cand["embedding"])
        cand_vec = stored_vec if stored_vec is not None else eng.embed_text(cand_text)
        score = EmbeddingEngine.cosine_similarity(incoming_vec, cand_vec)
        if score > best_score:
            best_score = score
            best_record = cand

    if best_record is not None and best_score >= eff_threshold:
        return {
            "is_duplicate": True,
            "existing_id": best_record.get("id"),
            "existing_record": best_record,
            "similarity": round(float(best_score), 4),
            "match_type": "semantic",
        }
    return _no_duplicate()
