"""Regression coverage for embedding provenance, failures and resumable generations."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.db.engine import Database
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.hybrid import HybridSearcher
from engramvault.search.reindex import index_status, reindex_database_embeddings


def insert(db, text, blob):
    conversation = NormalizedConversation(
        assistant="chatgpt",
        title=text,
        date="2026-01-01T00:00:00Z",
        external_ref=text,
        messages=[NormalizedMessage(role="user", text=text)],
    )
    db.insert_conversation_with_chunks(conversation, [(0, text, blob)])


def api_response(url, **kwargs):
    inputs = kwargs["json"]["input"]
    size = len(inputs) if isinstance(inputs, list) else 1
    return httpx.Response(
        200,
        request=httpx.Request("POST", url),
        json={"data": [{"index": n, "embedding": [1.0] * 384} for n in range(size)]},
    )


@pytest.mark.parametrize("use_numpy", [True, False])
def test_same_dimension_models_and_legacy_are_isolated(tmp_path, monkeypatch, use_numpy):
    import engramvault.search.hybrid as hybrid

    monkeypatch.setattr(hybrid, "HAS_NUMPY", use_numpy)
    monkeypatch.setattr(httpx, "post", api_response)
    db = Database(tmp_path / "vault.db")
    first = EmbeddingEngine(backend="api", model_name="first")
    second = EmbeddingEngine(backend="api", model_name="second")
    insert(db, "first document", first.embed_to_blob("first document"))
    insert(db, "second document", second.embed_to_blob("second document"))
    insert(db, "legacy document", bytes(first.embed_to_blob("legacy document")))
    searcher = HybridSearcher(db, first)
    assert [row["chunk_text"] for row in searcher.search_vector("document")] == ["first document"]
    searcher.embedder = second
    assert [row["chunk_text"] for row in searcher.search_vector("document")] == ["second document"]
    assert searcher.search_bm25("legacy")[0]["chunk_text"] == "legacy document"
    assert index_status(db, second)["index"]["unknown"] == 1
    with db.get_connection() as conn:
        conn.execute("UPDATE chunks SET embedding=? WHERE chunk_text='second document'", (bytes(1536),))
    assert searcher.search_vector("document") == []
    assert searcher.search_bm25("second")


def test_partial_api_failure_does_not_store_native_as_dense(tmp_path, monkeypatch):
    def partial(url, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"data": [{"index": 1, "embedding": [1.0] * 384}]},
        )

    monkeypatch.setattr(httpx, "post", partial)
    engine = EmbeddingEngine(backend="api", model_name="dense")
    blobs = engine.embed_batch_to_blobs(["missing", "valid"])
    assert blobs[0] is None
    assert blobs[1].space.backend == "api"
    assert engine.get_status()["degraded"]
    db = Database(tmp_path / "vault.db")
    insert(db, "lexical document", blobs[1])

    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("private endpoint")

    monkeypatch.setattr(httpx, "post", timeout)
    assert engine.embed_to_blob("failure") is None
    searcher = HybridSearcher(db, engine)
    assert searcher.hybrid_search("lexical")
    assert searcher.retrieval_status()["mode"] == "bm25"
    assert searcher.retrieval_status()["reason"] == "embedding_unavailable"
    monkeypatch.setattr(httpx, "post", api_response)
    assert searcher.search_vector("lexical")
    assert not engine.get_status()["degraded"]


def test_reindex_partial_restart_and_concurrent_lease(tmp_path, monkeypatch):
    path = tmp_path / "vault.db"
    db = Database(path)
    engine = EmbeddingEngine(backend="native")
    for text in ["alpha", "beta", "gamma", "delta"]:
        insert(db, text, None)
    original = engine.embed_batch_to_blobs

    def partial(texts, batch_size=32):
        return [
            None if text == "beta" else blob for text, blob in zip(texts, original(texts, batch_size))
        ]

    monkeypatch.setattr(engine, "embed_batch_to_blobs", partial)
    result = reindex_database_embeddings(db, engine, batch_size=2)
    assert result["status"] == "paused"
    job = result["index_status"]["reindex"]
    assert (job["completed"], job["failed"], job["pending"], job["total"]) == (3, 1, 0, 4)
    searcher = HybridSearcher(db, engine)
    assert searcher.search_vector("alpha") == []
    assert searcher.retrieval_status()["reason"] == "reindex_incomplete"

    # Simulate a process dying with an expired lease.
    with db.get_connection() as conn:
        conn.execute("UPDATE embedding_reindex SET state='running',lease_until=?", (time.time() - 1,))
    reopened = Database(path)
    fresh = EmbeddingEngine(backend="native")
    assert index_status(reopened, fresh)["reindex"]["state"] == "interrupted"
    ready, proceed = threading.Event(), threading.Event()
    new_original = fresh.embed_batch_to_blobs
    attempted = []

    def block(texts, batch_size=32):
        attempted.extend(texts)
        ready.set()
        assert proceed.wait(10)
        return new_original(texts, batch_size)

    monkeypatch.setattr(fresh, "embed_batch_to_blobs", block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reindex_database_embeddings, reopened, fresh)
        try:
            assert ready.wait(10)
            assert reindex_database_embeddings(db, engine)["status"] == "running"
            insert(db, "epsilon", fresh.embed_to_blob("epsilon"))
        finally:
            proceed.set()
        finished = future.result(timeout=10)
    assert finished["status"] == "success"
    assert attempted == ["beta"]
    final = finished["index_status"]["reindex"]
    assert final["generation"] == job["generation"]
    assert (final["completed"], final["failed"], final["pending"], final["total"]) == (5, 0, 0, 5)
    assert searcher.search_vector("alpha")


def test_invalid_api_payload_and_onnx_error(monkeypatch):
    def invalid(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "data": [{"embedding": ["invalid"] * 384}]
        })
    monkeypatch.setattr(httpx, "post", invalid)
    api = EmbeddingEngine(backend="api", model_name="dense")
    assert api.embed_to_blob("bad payload") is None
    assert api.get_status()["degraded"]

    class BrokenModel:
        def embed(self, *args, **kwargs):
            raise RuntimeError("ONNX unavailable")
    engine = EmbeddingEngine(backend="native")
    engine.backend_mode = "fastembed"
    engine.active_backend = "fastembed"
    engine._fastembed_model = BrokenModel()
    assert engine.embed_to_blob("failed") is None
    assert engine.embed_batch_to_blobs(["failed", "again"]) == [None, None]
    assert engine.get_status()["degraded"]
