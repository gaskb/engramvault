"""Retrieval evaluation with explicit relevance sets and deduplicated ranks."""

import time
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from engramvault.db.engine import Database
from engramvault.search.hybrid import HybridSearcher


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = round((pct / 100) * (len(ordered) - 1))
    return round(ordered[index], 2)


def _case_relevance(case: dict) -> tuple[str, set, list[str], bool]:
    """Explicit IDs take precedence over the legacy substring heuristic."""
    conv_ids = case.get("expected_conversation_ids")
    chunk_ids = case.get("expected_chunk_ids")
    if conv_ids is not None and chunk_ids is not None:
        raise ValueError("Choose either conversation or chunk relevance IDs for each query")
    unit = case.get("unit") or ("conversation" if conv_ids is not None else "chunk")
    if unit not in ("conversation", "chunk"):
        raise ValueError("Retrieval unit must be conversation or chunk")
    if (conv_ids is not None and unit != "conversation") or (chunk_ids is not None and unit != "chunk"):
        raise ValueError("Relevance ID type must agree with retrieval unit")
    ids = conv_ids if conv_ids is not None else chunk_ids
    substrings = case.get("expected_substrings") or []
    for field in (ids, substrings):
        if field is not None and (
            not isinstance(field, list) or not all(isinstance(value, str) for value in field)
        ):
            raise ValueError("Relevance labels must be arrays of strings")
    return unit, set(ids or []), [value.casefold() for value in substrings if value], ids is not None


def score_results(results: Sequence[dict], case: dict, k_values: Tuple[int, ...]) -> dict:
    unit, relevant, substrings, explicit = _case_relevance(case)
    field = "conversation_id" if unit == "conversation" else "id"
    seen = set()
    ranked = []
    for row in results:
        identifier = row.get(field)
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        if explicit:
            hit = identifier in relevant
        else:
            text = f"{row.get('conv_title') or ''} {row.get('chunk_text') or ''}".casefold()
            hit = any(value in text for value in substrings)
        ranked.append(hit)
    first = next((rank for rank, hit in enumerate(ranked, 1) if hit), None)
    return {
        "unit": unit,
        "relevance": "explicit_ids" if explicit else "legacy_substrings",
        "relevant_count": len(relevant) if explicit else None,
        "first_hit_rank": first,
        "reciprocal_rank": 1 / first if first else 0.0,
        "results_count": len(ranked),
        **{f"hit_rate@{k}": float(any(ranked[:k])) for k in k_values},
        **{
            f"recall@{k}": sum(ranked[:k]) / len(relevant) if explicit and relevant else None
            for k in k_values
        },
    }


def evaluate_retrieval(
    db: Database,
    golden_cases: Sequence[Dict[str, Any]],
    k_values: Tuple[int, ...] = (5, 10),
    searcher: Optional[HybridSearcher] = None,
    modes: tuple[str, ...] = ("bm25", "vector", "hybrid"),
    repeats: int = 1,
    cold_cache: bool = False,
) -> Dict[str, Any]:
    """Macro-averaged recall excludes cases with unknown or empty relevance sets."""
    if not k_values or any(type(k) is not int or not 1 <= k <= 50 for k in k_values):
        raise ValueError("K values must be integers between 1 and 50")
    if not 1 <= repeats <= 20:
        raise ValueError("Repeats must be between 1 and 20")
    srch = searcher or HybridSearcher(db)
    searches: Dict[str, Callable[..., Any]] = {
        "bm25": srch.search_bm25,
        "vector": srch.search_vector,
        "hybrid": srch.hybrid_search,
    }
    for case in golden_cases:
        _case_relevance(case)
    summary: Dict[str, Any] = {
        "total_queries": len(golden_cases),
        "k_values": list(k_values),
        "repeats": repeats,
        "modes": {},
    }

    for name in modes:
        search: Callable[..., Any] = searches[name]
        diagnostics: list[dict[str, Any]] = []
        degraded_queries = 0
        cold: list[float] = []
        warm: list[float] = []
        for index, case in enumerate(golden_cases):
            query = (case.get("query") or "").strip()
            limit = 50 if _case_relevance(case)[0] == "conversation" else max(k_values)
            current = HybridSearcher(db, srch.embedder) if cold_cache else srch
            if cold_cache:
                cold_searches: Dict[str, Callable[..., Any]] = {
                    "bm25": current.search_bm25,
                    "vector": current.search_vector,
                    "hybrid": current.hybrid_search,
                }
                search = cold_searches[name]
            for repeat in range(repeats):
                started = time.perf_counter()
                results = search(query, limit=limit, provider=case.get("provider")) if query else []
                elapsed = (time.perf_counter() - started) * 1000
                retrieval = current.retrieval_status() if query and name != "bm25" else None
                if retrieval and retrieval.get("degraded"):
                    degraded_queries += 1
                (cold if repeat == 0 and (cold_cache or index == 0) else warm).append(elapsed)
                if repeat == 0:
                    diagnostics.append(
                        {
                            "query": query,
                            "latency_ms": round(elapsed, 2),
                            "retrieval": retrieval,
                            **score_results(results, case, k_values),
                        }
                    )
        metrics = {}
        for k in k_values:
            for metric in (f"hit_rate@{k}", f"recall@{k}"):
                values = [row[metric] for row in diagnostics if row[metric] is not None]
                metrics[metric] = round(sum(values) / len(values), 4) if values else None
        latencies = cold + warm
        n = len(diagnostics)
        metrics.update(
            {
                "degraded_queries": degraded_queries,
                "recall_queries": sum(
                    row["relevant_count"] is not None and row["relevant_count"] > 0
                    for row in diagnostics
                ),
                "mrr": round(sum(row["reciprocal_rank"] for row in diagnostics) / n, 4) if n else None,
                "latency_avg_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                "latency_p50_ms": _percentile(latencies, 50),
                "latency_p95_ms": _percentile(latencies, 95),
                "first_query_ms": round(cold[0], 2) if cold else None,
                "cold_p50_ms": _percentile(cold, 50),
                "cold_p95_ms": _percentile(cold, 95),
                "subsequent_p50_ms": _percentile(warm, 50),
                "subsequent_p95_ms": _percentile(warm, 95),
                "per_query": diagnostics,
            }
        )
        summary["modes"][name] = metrics
    return summary
