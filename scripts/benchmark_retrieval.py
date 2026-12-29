#!/usr/bin/env python3
"""Build a disposable synthetic vault and measure retrieval quality and scaling."""

import argparse
import hashlib
import json
import os
import platform
import resource
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from engramvault.config import BM25_WEIGHT, RRF_K, VEC_WEIGHT
from engramvault.db.engine import Database
from engramvault.knowledge.taxonomy import reload_taxonomy
from engramvault.embedding_space import register_embedding
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.eval import evaluate_retrieval
from engramvault.search.hybrid import HybridSearcher

GOLDEN = Path(__file__).resolve().parents[1] / "benchmarks" / "retrieval_golden.json"
SIZES = (10_000, 100_000, 1_000_000)
MAX_SIZE = 1_000_000
BATCH = 500
DISTRACTORS = (
    "A fictional pottery workshop fires glazed tiles in a kiln.",
    "Un laboratorio immaginario misura la densità di campioni di argilla.",
    "The fictional orchard catalog describes apple blossom colors and harvest dates.",
    "Un osservatorio inventato registra la posizione di stelle e comete.",
    "A fictional bicycle workshop checks chain tension and wheel alignment.",
    "La biblioteca inventata ordina volumi di storia medievale e mappe.",
    "A fictional aquarium compares water temperature and salinity readings.",
    "Un museo immaginario cataloga sculture di marmo e tessuti decorativi.",
)


def _template(index: int) -> str:
    return f"{DISTRACTORS[index % len(DISTRACTORS)]} Batch category {index // len(DISTRACTORS):02d}."


def _document(index: int, documents: list[dict]) -> dict:
    if index < len(documents):
        return documents[index]
    variant = index % 128
    return {
        "id": f"distractor-{index:07d}",
        "provider": ["chatgpt", "claude", "gemini"][index % 3],
        "title": f"Synthetic distractor {index:07d}",
        "text": _template(variant),
    }


def populate(db: Database, engine: EmbeddingEngine, documents: list[dict], size: int) -> int:
    # Each distractor template is embedded once. Repeating exact template texts makes
    # large scale runs a test of SQLite/index retrieval, not model inference throughput.
    unique = list(
        dict.fromkeys([doc["text"] for doc in documents] + [_template(index) for index in range(128)])
    )
    blobs = engine.embed_batch_to_blobs(unique, batch_size=32)
    if any(blob is None for blob in blobs):
        raise RuntimeError("Embedding provider unavailable; benchmark cannot compare spaces")
    by_text = dict(zip(unique, blobs))
    with db.get_connection() as conn:
        spaces = {text: register_embedding(conn, blob) for text, blob in by_text.items()}
    for start in range(0, size, BATCH):
        docs = [_document(index, documents) for index in range(start, min(start + BATCH, size))]
        conversations, messages, chunks = [], [], []
        for doc in docs:
            identifier = doc["id"]
            cid, mid = f"conv-{identifier}", f"msg-{identifier}"
            date = doc.get("date", "2026-01-01")
            text = doc["text"]
            conversations.append(
                (
                    cid,
                    doc["provider"],
                    identifier,
                    doc["title"],
                    date,
                    hashlib.sha256(identifier.encode()).hexdigest(),
                )
            )
            messages.append((mid, cid, "user", text, date, 0))
            chunks.append((identifier, mid, cid, 0, text, by_text[text], spaces[text]))
        with db.get_connection() as conn:
            conn.executemany(
                "INSERT INTO conversations(id,provider,external_ref,title,created_at,content_hash) VALUES (?,?,?,?,?,?)",
                conversations,
            )
            conn.executemany(
                "INSERT INTO messages(id,conversation_id,role,content,ts,sequence_order) VALUES (?,?,?,?,?,?)",
                messages,
            )
            conn.executemany(
                "INSERT INTO chunks(id,message_id,conversation_id,chunk_index,chunk_text,embedding,embedding_space_id) VALUES (?,?,?,?,?,?,?)",
                chunks,
            )
    db.get_connection().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return len(unique)


def _rss_mib() -> float:
    # macOS returns bytes; Linux returns KiB.
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2)


def benchmark(size: int, backend: str, repeats: int, directory: Path) -> dict:
    fixture = json.loads(GOLDEN.read_text())
    if not len(fixture["documents"]) <= size <= MAX_SIZE:
        raise ValueError(f"Size must be between {len(fixture['documents'])} and {MAX_SIZE}")
    if backend not in ("native", "fastembed"):
        raise ValueError("Only native and FastEmbed are supported")
    # Conservative disk reservation for SQLite/table/index pages and WAL.
    if shutil.disk_usage(directory).free < size * 6000 + 100_000_000:
        raise RuntimeError("Insufficient free disk space for configured corpus size")
    with tempfile.TemporaryDirectory(prefix="engramvault-bench-", dir=directory) as work:
        path = Path(work) / "benchmark.db"
        db = Database(path)
        reload_taxonomy(Path(work) / "nonexistent-taxonomy.json")
        os.environ["ENGRAMVAULT_EMBEDDING_REVISION"] = "benchmark-v1"
        engine = EmbeddingEngine(backend=backend, model_name="default")
        if engine.active_backend != backend:
            raise RuntimeError(f"Requested backend {backend} is unavailable")
        start = time.perf_counter()
        templates = populate(db, engine, fixture["documents"], size)
        elapsed = time.perf_counter() - start
        report = {
            "dataset_version": fixture["version"],
            "corpus_chunks": size,
            "unique_embedded_templates": templates,
            "embedding": engine.current_space().as_dict(),
            "retrieval_configuration": {
                "rrf_k": RRF_K,
                "bm25_weight": BM25_WEIGHT,
                "vector_weight": VEC_WEIGHT,
            },
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
            },
            "population_seconds": round(elapsed, 2),
            "sqlite_bytes": path.stat().st_size,
            "sqlite_index_bytes": db.get_connection()
            .execute(
                "SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name LIKE 'idx_%' OR name LIKE 'chunks_fts_%'"
            )
            .fetchone()[0],
            "repeats": repeats,
            "modes": {},
        }
        for mode in ("bm25", "vector", "hybrid"):
            # New searcher for each mode: cold in-process vector cache, OS page cache is not cleared.
            searcher = HybridSearcher(db, engine)
            result = evaluate_retrieval(
                db,
                fixture["queries"],
                searcher=searcher,
                modes=(mode,),
                repeats=repeats,
                cold_cache=True,
            )
            report["modes"][mode] = result["modes"][mode]
            if report["modes"][mode]["degraded_queries"]:
                raise RuntimeError(f"Degraded retrieval during {mode} benchmark")
            report["modes"][mode]["process_peak_rss_mib"] = _rss_mib()
            del searcher
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--size", type=int, default=10_000, help="Corpus chunks (max 1M; 10k/100k/1M recommended)"
    )
    parser.add_argument("--backend", choices=("native", "fastembed"), default="native")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--work-dir", type=Path, default=Path(tempfile.gettempdir()))
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("--repeats must be between 1 and 20")
    try:
        report = benchmark(args.size, args.backend, args.repeats, args.work_dir)
    except (ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
