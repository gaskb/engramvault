import os
from pathlib import Path
from typing import Any, Dict, Optional

from engramvault.adapters.registry import detect_provider, parse_source
from engramvault.db.engine import Database
from engramvault.knowledge.extractor import KnowledgeExtractor
from engramvault.search.embeddings import EmbeddingEngine, get_shared_embedding_engine
from engramvault.seed.seed_data import chunk_text


def _has_explicit_llm_configured(db: Database) -> bool:
    """Returns True only when an LLM provider has been explicitly configured in DB or env."""
    from engramvault.settings.manager import SettingsManager

    active_prov = (db.get_setting("active_provider") or "").strip()
    env_key = (os.getenv("ENGRAMVAULT_LLM_API_KEY") or os.getenv("MEMORIA_LLM_API_KEY") or "").strip()
    env_prov = (os.getenv("ENGRAMVAULT_LLM_PROVIDER") or os.getenv("MEMORIA_LLM_PROVIDER") or "").strip()
    if not active_prov and not env_prov and (not env_key or env_key == "dummy"):
        return False
    return SettingsManager(db).get_llm_client().is_configured()


def ingest_source(
    source_path: Path | str,
    db: Database,
    provider: str = "auto",
    embedder: Optional[EmbeddingEngine] = None,
    extractor: Optional[KnowledgeExtractor] = None,
    append_only: bool = False,
) -> Dict[str, Any]:
    """
    Unified ingestion pipeline for archives, single files, or folders.
    Extracts conversations, chunks text, creates embeddings, and distills knowledge into the DB.
    Supports in-place upsert when (provider, external_ref) already exists with new messages (Issue #12).
    """
    p = Path(source_path)
    if not p.exists():
        raise FileNotFoundError(f"Sorgente non trovata: {p}")

    detected_provider = provider
    if provider == "auto":
        detected_provider = detect_provider(p)

    conversations = parse_source(p, provider=provider)
    if not conversations and p.is_file() and p.stat().st_size > 0:
        raise ValueError(f"Nessuna conversazione valida trovata in '{p.name}'. Formato non riconosciuto o corrotto.")

    embedder = embedder or get_shared_embedding_engine()
    use_heuristics = True
    if extractor is None:
        if _has_explicit_llm_configured(db):
            use_heuristics = False
        else:
            extractor = KnowledgeExtractor(db, trusted_source=False)

    imported = 0
    updated = 0
    skipped = 0

    for conv in conversations:
        chash = conv.compute_hash()
        if db.conversation_exists_by_hash(chash):
            skipped += 1
            continue

        raw_chunks = []
        for idx, msg in enumerate(conv.messages):
            for c_str in chunk_text(msg.text):
                raw_chunks.append((idx, c_str))

        blobs = embedder.embed_batch_to_blobs([c_str for _, c_str in raw_chunks]) if raw_chunks else []
        chunk_payloads = [
            (idx, c_str, blob)
            for (idx, c_str), blob in zip(raw_chunks, blobs)
        ]

        existing = None
        if conv.external_ref and conv.external_ref.strip():
            existing = db.get_conversation_by_external_ref(conv.assistant, conv.external_ref)

        if existing:
            conv_id = existing["id"]
            upd_info = db.update_conversation_with_chunks(conv_id, conv, chunk_payloads, append_only=append_only)
            prev_msg_count = upd_info.get("previous_message_count", 0)
            conv_record = db.get_conversation(conv_id)
            if conv_record and use_heuristics and extractor is not None:
                extractor.extract_from_conversation(
                    conv,
                    conv_id,
                    conv_record["messages"],
                    start_msg_index=prev_msg_count,
                )
            updated += 1
        else:
            conv_id = db.insert_conversation_with_chunks(conv, chunk_payloads)
            conv_record = db.get_conversation(conv_id)
            if conv_record and use_heuristics and extractor is not None:
                extractor.extract_from_conversation(conv, conv_id, conv_record["messages"])
            imported += 1

    return {
        "status": "success",
        "provider": detected_provider,
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "total": len(conversations),
        "source": str(p),
    }
