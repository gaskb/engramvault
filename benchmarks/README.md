# Synthetic bilingual retrieval benchmark

The [golden corpus](retrieval_golden.json) contains 12 entirely fictional EN/IT documents and nine labelled queries covering exact identifiers, paraphrases, negation, historical/current facts, and provider filtering. The labels identify relevant chunks or conversations for retrieval, including competing evidence where relevant. They do not measure whether an LLM answers correctly.

## Reproduce

Install the repository requirements and editable package, then run each configuration separately from the repository root.

```bash
python -m pip install -r requirements.txt
python -m pip install -e .
python scripts/benchmark_retrieval.py --backend native --size 128 --repeats 1
python scripts/benchmark_retrieval.py --backend native --size 10000 --repeats 2
python scripts/benchmark_retrieval.py --backend native --size 100000 --repeats 2
python scripts/benchmark_retrieval.py --backend fastembed --size 10000 --repeats 2
python scripts/benchmark_retrieval.py --backend fastembed --size 100000 --repeats 2
```

FastEmbed uses the default multilingual MiniLM model and requires a cached model or initial download. To use an existing cache offline, set `FASTEMBED_CACHE_PATH` and `HF_HUB_OFFLINE=1`. The native smoke benchmark is fully offline. The script always constructs its own disposable SQLite database, explicitly loads the bundled taxonomy and pins the default model. It records the actual embedding identity and RRF configuration, refuses a degraded backend, and removes its temporary database on completion. To run a million chunks, opt in with `--size 1000000`; choose a suitable `--work-dir`. Size is capped at one million chunks, repeat count at 20, and inserts are batched at 500. The script checks available disk space before building.

The large corpus repeats 128 deterministic distractor text templates with unique synthetic record IDs. Exact texts are embedded only once during construction. These runs measure SQLite/FTS and vector retrieval scalability under repeated distractors; they do not measure inference throughput for a million unique documents or represent a real user's archive. The default local search retrieves at most 50 chunks for conversation-level ranking before deduplicating. Quality metrics reflect that candidate limit.

## Metric definitions

- Hit Rate@K is the fraction of cases with at least one relevant unit in the top K deduplicated units.
- Recall@K is the macro-average of retrieved distinct relevant IDs divided by the size of the annotated relevant set. Cases with empty or unlabelled relevance sets are excluded from recall and counted in `recall_queries` only if eligible.
- MRR is the mean reciprocal rank of the first relevant unit. Misses contribute zero; an empty suite reports null.
- Legacy `expected_substrings` cases contribute to Hit Rate and MRR, but true recall is null for those cases. Explicit `expected_chunk_ids` or `expected_conversation_ids` take precedence. Existing consumers of the former misnamed `recall@K` field should migrate to `hit_rate@K` when comparing historical reports.
- Cold latency resets the in-process searcher/cache per query. Warm latency is measured by repeating the same query. SQLite's and the OS's page caches are not forcibly cleared, and model initialization is excluded. p50/p95 are nearest-rank samples on this small suite.
- Peak RSS is cumulative process high-water memory measured via `getrusage` (MiB), including the loaded embedding engine and database construction. SQLite total and index bytes are measured after a WAL checkpoint. Index size includes named SQL indexes and FTS chunk shadow tables.

## Results

The following measurements are from the actual fixture and code in this release. See the JSON reports for each run, including per-query metrics, backend/model identity, cold/warm latency, and configuration.

Environment: macOS-26.5.2-arm64-arm-64bit, Python 3.12.11, SQLite 3.49.1; Apple Silicon Mac, 8 CPU cores and 16 GiB RAM. FastEmbed used the existing model cache offline. Two repeats per query. Some measurements ran alongside routine release build/scan work, so latency is descriptive and will vary with load. No query-time degraded retrieval occurred. The 1,000,000-chunk native and FastEmbed configurations were **not run** in this release to limit local memory and runtime; use the opt-in commands above. No extrapolation is presented.

| Backend | Chunks | Mode | Hit@5 | Recall@5 | Recall@10 | MRR | Cold p50/p95 (ms) | Warm p50/p95 (ms) | Peak RSS (MiB) |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| native | 128 | bm25 | 0.889 | 0.833 | 0.833 | 0.889 | 0.38 / 0.74 | 0.33 / 0.73 | 65.8 |
| native | 128 | vector | 0.889 | 0.778 | 0.778 | 0.806 | 1.05 / 3.24 | 0.52 / 0.79 | 66.0 |
| native | 128 | hybrid | 0.889 | 0.833 | 0.833 | 0.889 | 1.65 / 2.42 | 1.13 / 1.91 | 66.0 |
| native | 10,000 | bm25 | 0.889 | 0.833 | 0.833 | 0.889 | 0.65 / 30.28 | 0.46 / 30.21 | 67.7 |
| native | 10,000 | vector | 0.778 | 0.667 | 0.667 | 0.778 | 62.95 / 87.92 | 12.66 / 14.22 | 107.4 |
| native | 10,000 | hybrid | 0.889 | 0.889 | 0.889 | 0.833 | 64.30 / 104.63 | 15.04 / 45.66 | 107.4 |
| native | 100,000 | bm25 | 0.889 | 0.833 | 0.833 | 0.889 | 0.95 / 350.39 | 0.71 / 343.73 | 67.6 |
| native | 100,000 | vector | 0.778 | 0.667 | 0.667 | 0.778 | 683.18 / 885.17 | 124.10 / 151.50 | 458.7 |
| native | 100,000 | hybrid | 0.889 | 0.889 | 0.889 | 0.833 | 730.75 / 1278.92 | 149.05 / 571.15 | 458.8 |
| fastembed | 10,000 | bm25 | 0.889 | 0.833 | 0.833 | 0.889 | 0.67 / 32.49 | 0.48 / 47.57 | 826.4 |
| fastembed | 10,000 | vector | 1.000 | 1.000 | 1.000 | 0.889 | 70.31 / 99.78 | 17.27 / 18.75 | 826.4 |
| fastembed | 10,000 | hybrid | 1.000 | 1.000 | 1.000 | 1.000 | 69.41 / 101.10 | 20.03 / 144.02 | 826.4 |
| fastembed | 100,000 | bm25 | 0.889 | 0.833 | 0.833 | 0.889 | 0.94 / 359.66 | 0.60 / 359.68 | 621.3 |
| fastembed | 100,000 | vector | 1.000 | 1.000 | 1.000 | 0.889 | 727.66 / 873.37 | 138.67 / 166.42 | 621.3 |
| fastembed | 100,000 | hybrid | 1.000 | 1.000 | 1.000 | 1.000 | 1036.84 / 1224.54 | 215.99 / 563.18 | 621.3 |

| Backend | Chunks | Build (s) | SQLite (MiB) | Indexes (MiB) | Report |
|---|---:|---:|---:|---:|---|
| native | 128 | 0.05 | 0.6 | 0.2 | [JSON](results/native-128.json) |
| native | 10,000 | 1.51 | 28.2 | 3.5 | [JSON](results/native-10000.json) |
| native | 100,000 | 19.97 | 280.2 | 34.7 | [JSON](results/native-100000.json) |
| fastembed | 10,000 | 2.58 | 28.2 | 3.5 | [JSON](results/fastembed-10000.json) |
| fastembed | 100,000 | 24.34 | 280.2 | 34.7 | [JSON](results/fastembed-100000.json) |

## Italiano

Il corpus contiene dodici documenti fittizi e nove query annotate in italiano e inglese. Le prove misurano il recupero delle evidenze, non l'accuratezza delle risposte di un LLM. I distrattori replicano testi sintetici deterministici per valutare la scalabilità di SQLite/FTS e dell'indice vettoriale. Nessuna trascrizione privata viene letta.

I comandi precedenti creano e cancellano un database temporaneo dedicato. FastEmbed richiede il modello nella cache o il download iniziale. La CI usa il backend nativo offline con 128 chunk. Hit Rate@K indica la presenza di almeno un risultato rilevante; Recall@K misura la frazione degli ID rilevanti effettivamente recuperati. Le vecchie annotazioni a sottostringa contribuiscono soltanto a Hit Rate e MRR. Le latenze a cache fredda riguardano il nuovo searcher, quelle a cache calda la ripetizione della stessa query. La cache del sistema operativo non viene svuotata.
