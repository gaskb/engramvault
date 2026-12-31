"""Write-time and query-time embedding helpers for the Knowledge Layer (#64)."""

import array
import logging
import math
from typing import Any, List, Optional, Tuple

from engramvault.embedding_space import EMBEDDING_DIM, EmbeddingSpace
from engramvault.search.embeddings import EmbeddingEngine

logger = logging.getLogger("engramvault.knowledge.embeddings")

_SHARED_KNOWLEDGE_EMBEDDER: Optional[EmbeddingEngine] = None
_EXPECTED_BYTES = EMBEDDING_DIM * 4


def get_knowledge_embedder(embedder: Optional[EmbeddingEngine] = None) -> EmbeddingEngine:
    global _SHARED_KNOWLEDGE_EMBEDDER
    if embedder is not None:
        return embedder
    if _SHARED_KNOWLEDGE_EMBEDDER is None:
        _SHARED_KNOWLEDGE_EMBEDDER = EmbeddingEngine()
    return _SHARED_KNOWLEDGE_EMBEDDER


def statement_embedding_text(
    subject: str,
    predicate: str,
    object_value: str,
    notes: Optional[str] = None,
) -> str:
    parts = [subject.strip(), predicate.strip(), object_value.strip()]
    if notes and notes.strip():
        parts.append(notes.strip()[:240])
    return " ".join(p for p in parts if p)


def decision_embedding_text(topic: str, decision_text: str) -> str:
    return " ".join(p for p in (topic.strip(), decision_text.strip()) if p)


def embed_knowledge_text(
    text: str,
    embedder: Optional[EmbeddingEngine] = None,
) -> Tuple[Optional[Any], Optional[str]]:
    """Computes a space-tagged embedding BLOB for a statement or decision; returns (None, None) when degraded."""
    clean = (text or "").strip()
    if not clean:
        return None, None
    try:
        eng = get_knowledge_embedder(embedder)
        blob = eng.embed_to_blob(clean)
        space: Optional[EmbeddingSpace] = getattr(blob, "space", None)
        if blob is not None and space is not None and len(blob) == _EXPECTED_BYTES:
            return blob, space.identity
    except Exception as exc:
        logger.debug("Knowledge layer embedding skipped (degraded fallback): %s", exc)
    return None, None


def blob_to_vector(blob: Optional[bytes]) -> Optional[List[float]]:
    """Unpacks a validated 384-dim little-endian float32 BLOB into a Python list."""
    if not blob or len(blob) != _EXPECTED_BYTES:
        return None
    arr = array.array("f")
    arr.frombytes(blob)
    if not all(math.isfinite(x) for x in arr):
        return None
    return list(arr)


def cosine_with_blob(query_vec: List[float], blob: Optional[bytes]) -> Optional[float]:
    vec = blob_to_vector(blob)
    if vec is None:
        return None
    return float(EmbeddingEngine.cosine_similarity(query_vec, vec))
