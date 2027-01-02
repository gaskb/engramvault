import argparse
import sys
from pathlib import Path
from engramvault.config import (
    DEFAULT_DB_PATH,
    DEFAULT_INCOMING_DIR,
    FORWARDED_ALLOW_IPS,
    PROXY_HEADERS,
    WATCH_INTERVAL,
)
from engramvault.db.engine import Database
from engramvault.ingest.pipeline import ingest_source
from engramvault.search.hybrid import HybridSearcher
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.seed.seed_data import seed_database


def cmd_init(args, db: Database):
    print(f"✓ Database inizializzato correttamente in: {db.db_path}")


def cmd_seed(args, db: Database):
    print("Popolamento database con conversazioni di esempio...")
    count = seed_database(db)
    print(f"✓ Inserite {count} nuove conversazioni di esempio.")
    stats = db.get_stats()
    print(f"Statistiche attuali: {stats}")


def cmd_ingest(args, db: Database):
    source_path = Path(args.path)
    if not source_path.exists():
        print(f"Errore: Percorso '{source_path}' non trovato.", file=sys.stderr)
        sys.exit(1)

    print(f"Avvio ingestione da: {source_path}...")
    res = ingest_source(source_path, db, provider=args.provider)
    print(
        f"✓ Ingestione completata ({res['provider']}): "
        f"{res['imported']} importate, {res['skipped']} saltate (totale: {res['total']})."
    )


def cmd_watch(args, db: Database):
    from engramvault.ingest.watcher import DropFolderWatcher
    watcher = DropFolderWatcher(
        db,
        incoming_dir=args.incoming_dir,
        poll_interval=args.interval,
    )
    print(f"Avvio monitoraggio cartella drop: '{watcher.incoming_dir}' (intervallo {args.interval}s)...")
    print("I file (.zip, .json, .jsonl, .md) verranno importati ed eliminati automaticamente.")
    watcher.run_forever()


def cmd_sync_claude_code(args, db: Database | None):
    from engramvault.sync.claude_code import ClaudeCodeSyncer
    syncer = ClaudeCodeSyncer(
        projects_dir=args.projects_dir,
        state_file=args.state_file,
        remote_url=args.remote,
        db=db if not args.remote else None,
        api_token=getattr(args, "api_token", None),
        exclude_patterns=args.exclude.split(",") if getattr(args, "exclude", None) else None,
        ignore_file=getattr(args, "ignore_file", None),
    )
    dest_desc = f"server remoto '{args.remote}'" if args.remote else f"database locale '{db.db_path if db is not None else ''}'"
    print(f"Sincronizzazione log Claude Code verso {dest_desc}...")
    print(f"Sorgente: {syncer.projects_dir}")

    res = syncer.sync(dry_run=args.dry_run)
    if args.dry_run:
        print(f"[DRY-RUN] Trovate {res['changed_count']} sessioni nuove o modificate:")
        for f in res.get("files", []):
            print(f"  - {f}")
    elif res.get("status") == "up_to_date":
        print("✓ Nessuna nuova sessione da sincronizzare (tutto aggiornato).")
    else:
        print(
            f"✓ Sincronizzazione completata: {res.get('synced_count', 0)} sessioni sincronizzate, "
            f"{res.get('error_count', 0)} errori."
        )
        if res.get("error_count", 0) > 0:
            sys.exit(1)


def cmd_sync_antigravity(args, db: Database | None):
    from engramvault.sync.antigravity import AntigravitySyncer
    syncer = AntigravitySyncer(
        antigravity_dir=args.antigravity_dir,
        state_file=args.state_file,
        remote_url=args.remote,
        db=db if not args.remote else None,
        api_token=getattr(args, "api_token", None),
        exclude_patterns=args.exclude.split(",") if getattr(args, "exclude", None) else None,
        ignore_file=getattr(args, "ignore_file", None),
    )
    dest_desc = f"server remoto '{args.remote}'" if args.remote else f"database locale '{db.db_path if db is not None else ''}'"
    print(f"Sincronizzazione sessioni Antigravity verso {dest_desc}...")
    print(f"Sorgente: {syncer.antigravity_dir}")

    res = syncer.sync(dry_run=args.dry_run)
    if args.dry_run:
        print(f"[DRY-RUN] Trovate {res['changed_count']} sessioni nuove o modificate:")
        for f in res.get("files", []):
            print(f"  - {f}")
    elif res.get("status") == "up_to_date":
        print("✓ Nessuna nuova sessione Antigravity da sincronizzare (tutto aggiornato).")
    else:
        print(
            f"✓ Sincronizzazione completata: {res.get('synced_count', 0)} sessioni sincronizzate, "
            f"{res.get('error_count', 0)} errori."
        )
        if res.get("error_count", 0) > 0:
            sys.exit(1)


def cmd_enrich(args, db: Database):
    from engramvault.knowledge.enricher import KnowledgeEnricher
    from engramvault.settings.manager import SettingsManager

    settings_mgr = SettingsManager(db)
    if args.provider and args.provider != "auto":
        llm = settings_mgr.get_llm_client(provider_name=args.provider, model=args.model)
    else:
        llm = settings_mgr.get_llm_client(model=args.model)
    enricher = KnowledgeEnricher(db, llm=llm, delay_between_calls=args.delay)
    wipe_all = bool(getattr(args, "wipe_all", False))
    eff_rebuild = bool(args.rebuild or wipe_all)
    if wipe_all:
        mode_desc = "ricostruzione totale (--rebuild --wipe-all)"
    elif eff_rebuild:
        mode_desc = "ricostruzione estratti (--rebuild, preserva USER_CONFIRMED/manuali)"
    else:
        mode_desc = "incrementale"
    print(f"Avvio pipeline di estrazione conoscenza [{mode_desc}]...")
    print(f"Modello: {enricher.status['extractor_model']} (delay: {args.delay}s)")

    batch_kwargs = {"limit": args.limit, "rebuild": eff_rebuild, "delay": args.delay}
    if wipe_all:
        batch_kwargs["wipe_all"] = True
    res = enricher.run_batch(**batch_kwargs)
    print(f"\n✓ Batch enrichment completato:")
    print(f"  - Elaborate       : {res['processed']} / {res['total_to_process']}")
    print(f"  - Nuovi fatti     : {res['new_facts']}")
    print(f"  - Nuove decisioni : {res['new_decisions']}")
    if res.get("error"):
        print(f"  - Errore          : {res['error']}")


def cmd_ask(args, db: Database):
    planner = QueryPlanner(db)
    res = planner.route_query(args.query, mode=args.mode)

    print("\n" + "="*70)
    print(f"DOMANDA: {args.query}")
    print(f"MODALITÀ ESEGUITA: [{res['mode'].upper()}]")
    print("="*70 + "\n")

    if res.get("answer"):
        print(res["answer"])
    elif res.get("results"):
        print(f"Trovati {len(res['results'])} passaggi pertinenti:\n")
        for idx, hit in enumerate(res["results"], 1):
            prov = hit.get("provider", "ai").upper()
            title = hit.get("conv_title", "")
            date = hit.get("created_at", "")[:10]
            role = hit.get("message_role", "")
            text = hit.get("chunk_text", "").strip()
            print(f"[{idx}] {prov} | '{title}' ({date}) - Autore: {role}")
            print(f"    RRF Score: {hit.get('rrf_score')} (BM25 rank: {hit.get('bm25_rank')}, Vec rank: {hit.get('vector_rank')})")
            print(f"    \"{text[:200]}...\"\n")


def cmd_search(args, db: Database):
    searcher = HybridSearcher(db)
    hits = searcher.hybrid_search(args.query, limit=args.limit, provider=args.provider)
    print(f"\nRisultati della Ricerca Ibrida per: \"{args.query}\" ({len(hits)} trovati)\n")
    for idx, hit in enumerate(hits, 1):
        print(f"[{idx}] {hit['provider'].upper()}: {hit['conv_title']} ({hit['created_at'][:10]})")
        print(f"    Punteggio RRF: {hit['rrf_score']} | Match: \"{hit['chunk_text'][:180].replace(chr(10), ' ')}...\"\n")


def cmd_entities(args, db: Database):
    entities = db.get_entities(category=args.category)
    print(f"\nCatalogo Entità ({len(entities)}):\n")
    for e in entities:
        stmts = db.get_statements(entity_id=e["id"])
        print(f"• [{e['category'].upper()}] {e['name']}")
        for s in stmts:
            badge = "FACT (Utente)" if s["statement_type"] == "FACT" else "CLAIM (AI)"
            curr = "ATTUALE" if s["is_current"] else "STORICO/DISMESSO"
            print(f"    └─ [{badge} - {curr}] {s['predicate']}: {s['object']} (dal {s['valid_from'][:10] if s['valid_from'] else 'N/D'})")


def cmd_decisions(args, db: Database):
    decisions = db.get_decisions(status=args.status)
    print(f"\nRegistro delle Decisioni ({len(decisions)}):\n")
    for d in decisions:
        print(f"• [{d['status']}] {d['topic']} ({d['decided_at'][:10]}):")
        print(f"    \"{d['decision_text']}\"")
        if d.get("conversation_title"):
            print(f"    Fonte: {d.get('conversation_provider')} - '{d.get('conversation_title')}'")
        print()


def cmd_timeline(args, db: Database):
    timeline = db.get_timeline(subject=args.subject)
    print(f"\nTimeline Eventi & Setup ({len(timeline)}):\n")
    for ev in timeline:
        dt = (ev.get("event_date") or "")[:10] or "N/D"
        st = ev.get("statement_type", "INFO")
        curr = " [ATTIVO]" if ev.get("is_current") else " [PASSATO]"
        print(f"• [{dt}] [{st}]{curr} {ev['subject']} -> {ev['predicate']}: {ev['object']}")


def cmd_stats(args, db: Database):
    stats = db.get_stats()
    print(f"\nStatistiche Vault '{db.db_path.name}':")
    for k, v in stats.items():
        print(f"  - {k:20s}: {v}")
    print()


def cmd_deduplicate(args, db: Database):
    print(f"Avvio deduplicazione conversazioni e pulizia rumore euristico su '{db.db_path.name}'...")
    dup_res = db.deduplicate_conversations()
    noise_res = db.cleanup_heuristic_noise()
    print("✓ Manutenzione completata:")
    print(f"  - Gruppi conversazioni uniti : {dup_res['groups_merged']}")
    print(f"  - Snapshot duplicati rimossi : {dup_res['conversations_deleted']}")
    print(f"  - Statement riassegnati      : {dup_res['statements_reassigned']}")
    print(f"  - Decisioni riassegnate      : {dup_res['decisions_reassigned']}")
    print(f"  - Falsi FACT rimossi         : {noise_res['statements_removed']}")
    print(f"  - Decisioni rumore rimosse   : {noise_res['decisions_removed']}")
    print(f"  - Entità orfane rimosse      : {noise_res['orphan_entities_removed']}")


def cmd_backup(args, db: Database):
    out_dir = getattr(args, "out_dir", None)
    keep = getattr(args, "keep", 7)
    res = db.backup_to(backup_dir=out_dir, keep=keep)
    size_mb = round(res["size_bytes"] / (1024 * 1024), 2)
    print(f"✓ Backup atomico completato in {res['duration_ms']}ms:")
    print(f"  - File      : {res['path']} ({size_mb} MB)")
    print(f"  - Ruotati   : {res['rotated_deleted']} snapshot obsoleti rimossi (keep={keep})")


def cmd_restore(args, _db: Database | None):
    target_db = getattr(args, "db", str(DEFAULT_DB_PATH))
    try:
        res = Database.restore_from(
            args.backup_path,
            target_db,
            master_key=getattr(args, "master_key", None),
            force=bool(getattr(args, "force", False)),
        )
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"Errore ripristino: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"✓ Ripristino completato (integrity_check={res['integrity']}):")
    print(f"  - Backup    : {res['backup_path']}")
    print(f"  - Target DB : {res['restored_path']}")
    if res.get("safety_snapshot"):
        print(f"  - Snapshot  : {res['safety_snapshot']}")
    if res.get("master_key_warning"):
        print(f"⚠️  WARNING: {res['master_key_warning']}", file=sys.stderr)


def cmd_reindex(args, db: Database):
    from engramvault.search.embeddings import get_shared_embedding_engine
    from engramvault.search.reindex import reindex_database_embeddings

    engine = get_shared_embedding_engine()
    res = reindex_database_embeddings(db, engine, batch_size=args.batch_size)
    status = res.get("status", "unknown")
    idx_status = res.get("index_status") or {}
    failed = ((idx_status.get("reindex") or {}).get("failed")) or 0
    print(f"✓ Reindex embeddings completato (status={status}):")
    print(f"  - Chunks elaborati     : {res.get('reindexed_chunks', 0)}")
    print(f"  - Statements elaborati : {res.get('reindexed_statements', 0)}")
    print(f"  - Decisions elaborate  : {res.get('reindexed_decisions', 0)}")
    print(f"  - Falliti              : {failed}")
    idx = idx_status.get("index") or {}
    if idx:
        print(f"  - Copertura chunks     : {idx.get('completed', 0)} / {idx.get('total', 0)}")


def cmd_merge_entity(args, db: Database):
    res = db.merge_entities(args.source_id, args.target_id)
    print(
        f"✓ Entità '{res['merged_source_name']}' ({res['merged_source_id']}) unita in "
        f"'{res['target_name']}' ({res['target_id']}): "
        f"{res['statements_reassigned']} statement e {res['relations_reassigned']} relazioni riassegnate."
    )


def cmd_draft_block(args, db: Database):
    try:
        draft = db.draft_memory_block_updates(
            label=args.label,
            limit=args.limit,
            since=args.since,
        )
    except LookupError as exc:
        print(f"Errore: {exc}", file=sys.stderr)
        sys.exit(1)

    print(
        f"\nBozza aggiornamenti Core Memory Block '{draft['label']}' ({draft['title']}):"
    )
    print(
        f"  - Budget     : {draft['used_chars']}/{draft['max_chars']} chars "
        f"({draft['remaining_chars']} residui)"
    )
    print(f"  - Categoria  : {draft['category'] or 'global'}")
    print(f"  - Dal        : {draft['since'] or 'inizio'}")
    print(
        f"  - Candidati  : {len(draft['candidate_lines'])} "
        f"(fatti: {draft['new_facts_count']}, decisioni: {draft['new_decisions_count']}, "
        f"fuori budget: {draft['overflow_count']})"
    )
    if not draft["candidate_lines"]:
        print("\nNessun nuovo fatto o decisione verificata da proporre.\n")
        return

    print("\n--- Proposta append (entro budget) ---")
    print(draft["suggested_append"] or "(nessuna riga entra nel budget residuo)")
    if draft["overflow_count"] > 0:
        print(
            f"\n⚠️  {draft['overflow_count']} righe superano il budget residuo: "
            "valuta una compattazione manuale prima di applicare."
        )

    if getattr(args, "apply", False):
        if not draft["suggested_append"]:
            print("Nessuna modifica applicata (budget residuo insufficiente).", file=sys.stderr)
            sys.exit(1)
        updated = db.update_memory_block(
            label=draft["label"],
            content=draft["suggested_append"],
            operation="append",
            reviewer="user",
        )
        print(
            f"\n✓ Blocco '{updated['label']}' aggiornato "
            f"({updated['used_chars']}/{updated['max_chars']} chars)."
        )


def cmd_serve(args, db: Database):
    import uvicorn
    from engramvault.web.app import create_app
    app = create_app(db.db_path)
    print(f"Avvio Dashboard Web su http://{args.host}:{args.port}")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        proxy_headers=getattr(args, "proxy_headers", PROXY_HEADERS),
        forwarded_allow_ips=getattr(args, "forwarded_allow_ips", FORWARDED_ALLOW_IPS),
    )


def main():
    base_parser = argparse.ArgumentParser(add_help=False)
    base_parser.add_argument("--db", default=argparse.SUPPRESS, help="Percorso file SQLite vault.db")

    parser = argparse.ArgumentParser(
        prog="engramvault",
        parents=[base_parser],
        description="EngramVault: AI Conversation Vault & Epistemic Knowledge Layer",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = subparsers.add_parser("init", parents=[base_parser], help="Inizializza il database SQLite")
    p_init.set_defaults(func=cmd_init)

    # seed
    p_seed = subparsers.add_parser("seed", parents=[base_parser], help="Carica dati di esempio realistici")
    p_seed.set_defaults(func=cmd_seed)

    # ingest
    p_ingest = subparsers.add_parser("ingest", parents=[base_parser], help="Importa conversazioni da file o directory")
    p_ingest.add_argument("path", help="Percorso del file export (JSON/ZIP/JSONL/MD) o cartella")
    p_ingest.add_argument("--provider", default="auto", choices=["auto", "antigravity", "chatgpt", "claude", "claude_code", "gemini", "markdown", "normalized"])
    p_ingest.set_defaults(func=cmd_ingest)

    # watch (Issue #4)
    p_watch = subparsers.add_parser("watch", parents=[base_parser], help="Monitora cartella drop incoming per ingest ed eliminazione automatica")
    p_watch.add_argument("--incoming-dir", default=str(DEFAULT_INCOMING_DIR), help="Cartella monitorata")
    p_watch.add_argument("--interval", type=int, default=WATCH_INTERVAL, help="Intervallo di scansione in secondi")
    p_watch.set_defaults(func=cmd_watch)

    # sync (Issue #3)
    p_sync = subparsers.add_parser("sync", parents=[base_parser], help="Comandi di sincronizzazione log")
    sync_sub = p_sync.add_subparsers(dest="sync_target", required=True)
    p_sync_claude = sync_sub.add_parser("claude-code", parents=[base_parser], help="Sincronizza sessioni Claude Code (~/.claude/projects/)")
    p_sync_claude.add_argument("--remote", default=None, help="URL dell'istanza remota (es. http://localhost:5006)")
    p_sync_claude.add_argument("--api-token", default=None, help="Bearer token scoped (memory:write) per istanze protette")
    p_sync_claude.add_argument("--projects-dir", default=None, help="Percorso alternativo ~/.claude/projects")
    p_sync_claude.add_argument("--state-file", default=None, help="Percorso file di stato tracking")
    p_sync_claude.add_argument("--exclude", default=None, help="Pattern di esclusione separati da virgola (es. '*/stipendio*,*privato*')")
    p_sync_claude.add_argument("--ignore-file", default=None, help="Percorso a un file di pattern da ignorare")
    p_sync_claude.add_argument("--dry-run", action="store_true", help="Mostra solo le sessioni da sincronizzare senza inviarle")
    p_sync_claude.set_defaults(func=cmd_sync_claude_code)

    p_sync_anti = sync_sub.add_parser("antigravity", parents=[base_parser], help="Sincronizza sessioni Antigravity (~/.gemini/antigravity/)")
    p_sync_anti.add_argument("--remote", default=None, help="URL dell'istanza remota (es. http://localhost:5006)")
    p_sync_anti.add_argument("--api-token", default=None, help="Bearer token scoped (memory:write) per istanze protette")
    p_sync_anti.add_argument("--antigravity-dir", default=None, help="Percorso alternativo ~/.gemini/antigravity")
    p_sync_anti.add_argument("--state-file", default=None, help="Percorso file di stato tracking")
    p_sync_anti.add_argument("--exclude", default=None, help="Pattern di esclusione separati da virgola (es. '*/stipendio*,*privato*')")
    p_sync_anti.add_argument("--ignore-file", default=None, help="Percorso a un file di pattern da ignorare")
    p_sync_anti.add_argument("--dry-run", action="store_true", help="Mostra solo le sessioni da sincronizzare senza inviarle")
    p_sync_anti.set_defaults(func=cmd_sync_antigravity)

    # enrich (Issue #2)
    p_enrich = subparsers.add_parser("enrich", parents=[base_parser], help="Pipeline batch di estrazione e arricchimento conoscenza")
    p_enrich.add_argument("--limit", type=int, default=None, help="Numero massimo di conversazioni da elaborare")
    p_enrich.add_argument("--provider", default=None, choices=["auto", "anthropic", "openai", "gemini", "grok", "deepseek", "qwen", "openrouter", "ollama"], help="Provider LLM da usare")
    p_enrich.add_argument("--model", default=None, help="Modello LLM specifico per estrazione")
    p_enrich.add_argument("--rebuild", action="store_true", help="Ri-estrae da zero la conoscenza derivata dalle conversazioni (preserva USER_CONFIRMED e record manuali)")
    p_enrich.add_argument("--wipe-all", action="store_true", help="Con --rebuild, rimuove anche i record USER_CONFIRMED e manuali")
    p_enrich.add_argument("--delay", type=float, default=0.1, help="Ritardo in secondi tra le chiamate LLM")
    p_enrich.set_defaults(func=cmd_enrich)

    # ask
    p_ask = subparsers.add_parser("ask", parents=[base_parser], help="Fai una domanda alla tua memoria AI")
    p_ask.add_argument("query", help="Testo della domanda")
    p_ask.add_argument("--mode", default="auto", choices=["auto", "extractive", "structured", "synthetic"])
    p_ask.set_defaults(func=cmd_ask)

    # search
    p_search = subparsers.add_parser("search", parents=[base_parser], help="Ricerca ibrida nei messaggi")
    p_search.add_argument("query", help="Termini di ricerca")
    p_search.add_argument("--limit", type=int, default=10)
    p_search.add_argument("--provider", default=None)
    p_search.set_defaults(func=cmd_search)

    # entities
    p_entities = subparsers.add_parser("entities", parents=[base_parser], help="Elenca le entità estratte")
    p_entities.add_argument("--category", default=None)
    p_entities.set_defaults(func=cmd_entities)

    # decisions
    p_dec = subparsers.add_parser("decisions", parents=[base_parser], help="Elenca le decisioni registrate")
    p_dec.add_argument("--status", default=None)
    p_dec.set_defaults(func=cmd_decisions)

    # timeline
    p_time = subparsers.add_parser("timeline", parents=[base_parser], help="Visualizza cronologia evolutiva")
    p_time.add_argument("--subject", default=None)
    p_time.set_defaults(func=cmd_timeline)

    # stats
    p_stats = subparsers.add_parser("stats", parents=[base_parser], help="Mostra statistiche del database")
    p_stats.set_defaults(func=cmd_stats)

    # deduplicate (Issues #12 & #13)
    p_dedup = subparsers.add_parser(
        "deduplicate",
        parents=[base_parser],
        help="Unisce snapshot conversazioni duplicate (external_ref) e rimuove falsi positivi euristici",
    )
    p_dedup.set_defaults(func=cmd_deduplicate)

    # backup (Issue #16)
    p_backup = subparsers.add_parser(
        "backup",
        parents=[base_parser],
        help="Crea un backup atomico online del database SQLite tramite VACUUM INTO",
    )
    p_backup.add_argument("--out-dir", default=None, help="Cartella di destinazione dei backup")
    p_backup.add_argument("--keep", type=int, default=7, help="Numero massimo di snapshot da conservare")
    p_backup.set_defaults(func=cmd_backup)

    # restore (Issue #77)
    p_restore = subparsers.add_parser(
        "restore",
        parents=[base_parser],
        help="Ripristina un backup SQLite verificato con snapshot di sicurezza e check master key",
    )
    p_restore.add_argument("backup_path", help="Percorso del file di backup .db da ripristinare")
    p_restore.add_argument("--master-key", default=None, help="Master key esplicita per verificare la decifratura dei segreti")
    p_restore.add_argument("--force", action="store_true", help="Forza il ripristino anche se rileva un processo server attivo")
    p_restore.set_defaults(func=cmd_restore)

    # reindex (Issue #77)
    p_reindex = subparsers.add_parser(
        "reindex",
        parents=[base_parser],
        help="Re-indicizza gli embedding vettoriali del database nel backend attivo",
    )
    p_reindex.add_argument("--batch-size", type=int, default=64, help="Dimensione batch per reindex")
    p_reindex.set_defaults(func=cmd_reindex)

    # merge-entity (Issue #17)
    p_merge = subparsers.add_parser(
        "merge-entity",
        parents=[base_parser],
        help="Unisce un'entità sorgente in un'entità target nel Knowledge Graph",
    )
    p_merge.add_argument("source_id", help="ID dell'entità da unire/rimuovere")
    p_merge.add_argument("target_id", help="ID dell'entità canonica di destinazione")
    p_merge.set_defaults(func=cmd_merge_entity)

    # draft-block (Issue #85)
    p_draft = subparsers.add_parser(
        "draft-block",
        parents=[base_parser],
        help="Genera una bozza leggera (zero-LLM) di aggiornamenti per un Core Memory Block dai fatti/decisioni verificati",
    )
    p_draft.add_argument("label", help="Label del Core Memory Block (es. active_projects)")
    p_draft.add_argument("--limit", type=int, default=20, help="Numero massimo di righe candidate (default: 20)")
    p_draft.add_argument("--since", default=None, help="Timestamp ISO UTC di taglio (default: updated_at del blocco)")
    p_draft.add_argument("--apply", action="store_true", help="Accoda subito al blocco le righe che rientrano nel budget")
    p_draft.set_defaults(func=cmd_draft_block)

    # serve
    p_serve = subparsers.add_parser("serve", parents=[base_parser], help="Avvia il server web dashboard")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument(
        "--proxy-headers",
        action=argparse.BooleanOptionalAction,
        default=PROXY_HEADERS,
        help="Abilita lettura X-Forwarded-Proto/X-Forwarded-For da reverse proxy fidati",
    )
    p_serve.add_argument(
        "--forwarded-allow-ips",
        default=FORWARDED_ALLOW_IPS,
        help="IP/CIDR reverse proxy fidati per header X-Forwarded-* (default: loopback + RFC1918)",
    )
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args()
    # Skip creating local vault.db / .bootstrap / .engramvault.key for remote sync or restore (#77)
    skip_local_db = (args.command == "sync" and bool(getattr(args, "remote", None))) or (
        args.command == "restore"
    )
    db = None if skip_local_db else Database(getattr(args, "db", str(DEFAULT_DB_PATH)))
    args.func(args, db)


if __name__ == "__main__":
    main()
