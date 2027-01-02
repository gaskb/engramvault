#!/usr/bin/env python3
"""CLI script to run the local EngramVault retrieval benchmark (Hit Rate@K, Recall@K, MRR, latency)."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

# Ensure project root is importable when invoked as `python scripts/eval_retrieval.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engramvault.config import DEFAULT_DB_PATH
from engramvault.db.engine import Database
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.eval import evaluate_retrieval

DEFAULT_GOLDEN_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "retrieval_golden.json"


def _seed_golden_documents(db: Database, documents: list) -> None:
    """Populates an ephemeral benchmark DB from a golden dataset dict (`documents` + `queries`)."""
    engine = EmbeddingEngine()
    with db.get_connection() as conn:
        for doc in documents:
            doc_id = doc["id"]
            conv_id = f"conv-{doc_id}"
            msg_id = f"msg-{doc_id}"
            text = doc["text"]
            created_at = doc.get("date", "2026-01-01")
            conn.execute(
                "INSERT OR IGNORE INTO conversations (id, provider, external_ref, title, created_at, content_hash, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, '{}')",
                (conv_id, doc.get("provider", "chatgpt"), doc_id, doc.get("title", doc_id), created_at, f"hash-{doc_id}"),
            )
            conn.execute(
                "INSERT OR IGNORE INTO messages (id, conversation_id, role, content, ts, sequence_order, metadata_json) "
                "VALUES (?, ?, 'user', ?, ?, 0, '{}')",
                (msg_id, conv_id, text, created_at),
            )
            blob = engine.embed_to_blob(text)
            from engramvault.embedding_space import register_embedding

            conn.execute(
                "INSERT OR IGNORE INTO chunks (id, message_id, conversation_id, chunk_index, chunk_text, embedding, embedding_space_id) "
                "VALUES (?, ?, ?, 0, ?, ?, ?)",
                (doc_id, msg_id, conv_id, text, blob, register_embedding(conn, blob)),
            )
        conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="EngramVault local retrieval benchmark (Hit Rate@K, Recall@K, MRR)"
    )
    parser.add_argument("--db", type=Path, default=None, help="Path to SQLite vault.db (optional for bundled golden dataset)")
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN_PATH, help="Path to golden queries JSON file")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output raw JSON report")
    args = parser.parse_args()

    raw_golden = json.loads(args.golden.read_text(encoding="utf-8"))
    documents = []
    if isinstance(raw_golden, dict) and isinstance(raw_golden.get("queries"), list):
        golden_cases = raw_golden["queries"]
        documents = raw_golden.get("documents") or []
    elif isinstance(raw_golden, list):
        golden_cases = raw_golden
    else:
        raise SystemExit("Golden file must be a JSON array of query objects or a benchmark object with 'queries'.")

    if args.db is not None:
        db = Database(args.db)
        report = evaluate_retrieval(db, golden_cases)
    elif documents:
        with tempfile.TemporaryDirectory(prefix="engramvault_eval_") as tmp_dir:
            db = Database(Path(tmp_dir) / "eval.db")
            _seed_golden_documents(db, documents)
            report = evaluate_retrieval(db, golden_cases)
    else:
        db = Database(DEFAULT_DB_PATH)
        report = evaluate_retrieval(db, golden_cases)

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return

    print(f"EngramVault Retrieval Benchmark ({report['total_queries']} queries)")
    print(
        f"{'Mode':<10} {'Hit Rate@5':>12} {'Hit Rate@10':>12} {'Recall@5':>10} {'Recall@10':>10} {'MRR':>10} {'p50 ms':>10} {'p95 ms':>10}"
    )
    for mode, metrics in report["modes"].items():
        fields = [
            "hit_rate@5",
            "hit_rate@10",
            "recall@5",
            "recall@10",
            "mrr",
            "latency_p50_ms",
            "latency_p95_ms",
        ]
        columns = ["N/A" if metrics[key] is None else f"{metrics[key]:.4f}" for key in fields]
        print(
            f"{mode:<10} "
            + "".join(f"{value:>12}" for value in columns[:2])
            + "".join(f"{value:>10}" for value in columns[2:])
        )
        print(
            f"  Recall-eligible queries: {metrics['recall_queries']}; degraded calls: {metrics['degraded_queries']}"
        )


if __name__ == "__main__":
    main()
