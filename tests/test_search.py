from pathlib import Path
import pytest

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.db.engine import Database
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.hybrid import HybridSearcher, clean_fts_query


@pytest.fixture
def seeded_search_db(tmp_path: Path):
    db_file = tmp_path / "search_test.db"
    db = Database(db_file)
    embedder = EmbeddingEngine()

    c1 = NormalizedConversation(
        assistant="chatgpt",
        title="Cassette TDK e Maxell",
        date="2024-03-01T00:00:00Z",
        external_ref="1",
        messages=[
            NormalizedMessage(role="user", text="Ho comprato le TDK SA-X e le Maxell XLII."),
            NormalizedMessage(role="assistant", text="Ottimi nastri al cromo Type II per la registrazione."),
        ],
    )

    c2 = NormalizedConversation(
        assistant="claude",
        title="Registrare chitarre rock",
        date="2024-04-01T00:00:00Z",
        external_ref="2",
        messages=[
            NormalizedMessage(role="user", text="Come si registra un brano rock su nastro?"),
            NormalizedMessage(role="assistant", text="Per il rock serve saturazione calda, usa nastri ad alto bias."),
        ],
    )

    for c in [c1, c2]:
        chunks = []
        for idx, m in enumerate(c.messages):
            blob = embedder.embed_to_blob(m.text)
            chunks.append((idx, m.text, blob))
        db.insert_conversation_with_chunks(c, chunks)

    return db, embedder


def test_embedding_cosine():
    engine = EmbeddingEngine()
    v1 = engine.embed_text("server docker container proxmox homelab")
    v2 = engine.embed_text("nodo container docker compose proxmox")
    v3 = engine.embed_text("ricetta torta alle mele e farina")

    sim1_2 = engine.cosine_similarity(v1, v2)
    sim1_3 = engine.cosine_similarity(v1, v3)

    assert sim1_2 > sim1_3
    assert sim1_2 > 0.20


def test_clean_fts_query():
    assert clean_fts_query('TDK "SA-X"!') != ""
    assert '"TDK"*' in clean_fts_query("TDK SA-X")


def test_hybrid_search(seeded_search_db):
    db, embedder = seeded_search_db
    searcher = HybridSearcher(db, embedder)

    # Search exact model name
    results = searcher.hybrid_search("TDK SA-X")
    assert len(results) > 0
    assert "TDK SA-X" in results[0]["chunk_text"]
    assert results[0]["bm25_rank"] is not None

    # Search topic
    rock_results = searcher.hybrid_search("musica rock e chitarre")
    assert len(rock_results) > 0
    assert any("rock" in r["chunk_text"].lower() for r in rock_results)


def test_vector_cache_invalidates_on_equal_count_replace_and_reindex(seeded_search_db):
    from engramvault.search.embeddings import reindex_database_embeddings

    db, embedder = seeded_search_db
    searcher = HybridSearcher(db, embedder)
    searcher._ensure_vector_cache()
    initial_ids = list(searcher._cached_chunk_ids)
    initial_epoch = searcher._cached_epoch

    # Delete one conversation and insert another with the exact same number of chunks (1)
    convs = db.list_conversations(limit=10)
    assert len(convs) >= 1
    target_id = convs[0]["id"]
    assert db.delete_conversation(target_id) is True

    new_conv = NormalizedConversation(
        assistant="chatgpt",
        external_ref="ref-replacement",
        title="Replacement Chat",
        date="2026-11-15T00:00:00Z",
        messages=[NormalizedMessage(role="user", text="Nuovo server WireGuard su Proxmox")],
    )
    db.insert_conversation_with_chunks(
        new_conv, [(0, "Nuovo server WireGuard su Proxmox", embedder.embed_to_blob("Nuovo server WireGuard su Proxmox"))]
    )

    # Even though total chunk count is unchanged, epoch must trigger cache refresh
    searcher._ensure_vector_cache()
    assert searcher._cached_epoch > initial_epoch
    assert searcher._cached_chunk_ids != initial_ids

    # Reindex must also bump epoch and refresh cache
    epoch_before_reindex = searcher._cached_epoch
    reindex_database_embeddings(db, engine=embedder)
    searcher._ensure_vector_cache()
    assert searcher._cached_epoch > epoch_before_reindex
