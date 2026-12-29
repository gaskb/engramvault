#!/usr/bin/env python3
"""CLI script to run the local EngramVault retrieval benchmark (Hit Rate@K, Recall@K, MRR, latency)."""

import argparse
import json
from pathlib import Path

from engramvault.config import DEFAULT_DB_PATH
from engramvault.db.engine import Database
from engramvault.search.eval import evaluate_retrieval


def main() -> None:
    parser = argparse.ArgumentParser(
        description="EngramVault local retrieval benchmark (Hit Rate@K, Recall@K, MRR)"
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to SQLite vault.db")
    parser.add_argument("--golden", type=Path, required=True, help="Path to golden queries JSON file")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output raw JSON report")
    args = parser.parse_args()

    golden_cases = json.loads(args.golden.read_text(encoding="utf-8"))
    if not isinstance(golden_cases, list):
        raise SystemExit("Golden file must contain a JSON array of query objects.")

    db = Database(args.db)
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
