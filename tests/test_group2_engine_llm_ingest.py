"""Group 2 core engine regression tests (#71, #72, #73)."""

import json
import zipfile
from pathlib import Path
from typing import List

from fastapi.testclient import TestClient

from engramvault.adapters.chatgpt import parse_chatgpt
from engramvault.adapters.claude_code import parse_claude_code
from engramvault.adapters.gemini import parse_gemini
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.embedding_space import EMBEDDING_DIM, EmbeddedBlob, EmbeddedVector, EmbeddingSpace
from engramvault.ingest.watcher import DropFolderWatcher
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.embeddings import get_knowledge_embedder
from engramvault.knowledge.enricher import KnowledgeEnricher
from engramvault.llm.client import LLMClient
from engramvault.search.embeddings import (
    EmbeddingEngine,
    get_shared_embedding_engine,
    set_shared_embedding_engine,
)
from engramvault.search.hybrid import HybridSearcher
from engramvault.settings.manager import SettingsManager
from engramvault.sync.claude_code import ClaudeCodeSyncer
from legacy_app_fixture import ADMIN_HEADERS, create_legacy_app


# --- Issue #71: FastEmbed cold-start knowledge search, shared embedder, stored BLOB dedup ---


class _ColdStartDenseEmbedder(EmbeddingEngine):
    """Emulates FastEmbed cold start where _source_dimension starts as None until first embed_text()."""

    def __init__(self):
        self.backend_mode = "fastembed"
        self.active_backend = "fastembed"
        self.model_name = "mock-multilingual-minilm"
        self.configured_model = self.model_name
        self.revision = "test"
        self._source_dimension = None
        self._dense_space = None
        self._fastembed_artifact = "mock-artifact"
        self._initialization_error = None
        self._last_error = None
        self.embed_calls = 0

    def current_space(self):
        if self._source_dimension is None:
            return None
        return EmbeddingSpace("fastembed", self.model_name, self.revision, "mock-cfg", self._source_dimension)

    def embed_text(self, text: str) -> EmbeddedVector:
        self.embed_calls += 1
        self._source_dimension = EMBEDDING_DIM
        space = self.current_space()
        vec = [0.0] * EMBEDDING_DIM
        low = (text or "").lower()
        if any(k in low for k in ("network", "rete", "vpn", "wireguard", "proxy")):
            vec[0] = 1.0
        else:
            vec[1] = 1.0
        return EmbeddedVector(vec, space)

    def embed_to_blob(self, text: str) -> EmbeddedBlob:
        vec = self.embed_text(text)
        return self._index_blob(vec, vec.space)


def test_issue71_cold_start_dense_knowledge_search_works_on_first_query_and_embeds_once(tmp_path: Path):
    db = Database(tmp_path / "cold_start.db")
    writer_eng = _ColdStartDenseEmbedder()
    set_shared_embedding_engine(writer_eng)
    try:
        db.insert_statement(
            StatementRecord(
                id="s-vpn",
                entity_id=db.upsert_entity("Gateway", "homelab_infra"),
                statement_type="FACT",
                subject="Gateway",
                predicate="uses",
                object="rete wireguard",
                author="user",
                verification_status="USER_CONFIRMED",
            )
        )
        db.insert_decision(
            DecisionRecord(
                id="d-vpn",
                topic="Accesso Remoto",
                decision_text="Usare vpn wireguard su router",
                status="ADOPTED",
                author="user",
                verification_status="USER_CONFIRMED",
                decided_at="2026-12-31T00:00:00Z",
            )
        )

        # Simulate fresh container restart: brand-new cold embedder with _source_dimension=None
        cold_eng = _ColdStartDenseEmbedder()
        assert cold_eng.current_space() is None
        set_shared_embedding_engine(cold_eng)

        res = db.search_knowledge("network proxy", limit=5)
        assert any(s["id"] == "s-vpn" for s in res["statements"])
        assert any(d["id"] == "d-vpn" for d in res["decisions"])
        # Query embedded strictly once across both statements and decisions
        assert cold_eng.embed_calls == 1
    finally:
        set_shared_embedding_engine(None)


def test_issue71_shared_embedder_singleton_and_stored_blob_dedup(tmp_path: Path):
    set_shared_embedding_engine(None)
    db = Database(tmp_path / "shared.db")
    searcher = HybridSearcher(db)
    assert searcher.embedder is get_shared_embedding_engine()
    assert get_knowledge_embedder() is searcher.embedder

    # Verify dedup reuses stored BLOBs on decisions without re-embedding every candidate
    cold_eng = _ColdStartDenseEmbedder()
    set_shared_embedding_engine(cold_eng)
    try:
        for i in range(5):
            db.insert_decision(
                DecisionRecord(
                    id=f"d-{i}",
                    topic=f"Topic {i}",
                    decision_text=f"General choice {i}",
                    status="ADOPTED",
                    author="user",
                    verification_status="USER_CONFIRMED",
                    decided_at="2026-12-31T00:00:00Z",
                )
            )
        cold_eng.embed_calls = 0
        find_duplicate_decision(db, "Another Topic", "Different choice", embedder=cold_eng)
        # 1 call for candidate retrieval + 1 call for incoming_vec, ZERO calls for the 5 stored candidates
        assert cold_eng.embed_calls <= 2
    finally:
        set_shared_embedding_engine(None)


# --- Issue #72: ENGRAMVAULT_LLM_* env vars, unconfigured default Ollama, transient enrich error ---


def test_issue72_engramvault_llm_env_vars_and_unconfigured_clean_default(tmp_path: Path, monkeypatch):
    for var in (
        "ENGRAMVAULT_LLM_PROVIDER",
        "ENGRAMVAULT_LLM_API_KEY",
        "ENGRAMVAULT_LLM_MODEL",
        "ENGRAMVAULT_LLM_BASE_URL",
        "MEMORIA_LLM_PROVIDER",
        "MEMORIA_LLM_API_KEY",
        "MEMORIA_LLM_MODEL",
        "MEMORIA_LLM_BASE_URL",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "XAI_API_KEY",
        "GROK_API_KEY",
        "DASHSCOPE_API_KEY",
        "QWEN_BASE_URL",
        "DASHSCOPE_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    db = Database(tmp_path / "clean_llm.db")
    mgr = SettingsManager(db)
    # Clean container with no LLM settings must NOT treat default localhost Ollama as configured
    assert mgr.is_provider_configured("qwen") is False
    assert mgr.get_llm_client().is_configured() is False

    # Setting ENGRAMVAULT_LLM_* env vars (without MEMORIA_*) configures provider, key, and model
    monkeypatch.setenv("ENGRAMVAULT_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("ENGRAMVAULT_LLM_API_KEY", "ev-test-gemini-key")
    monkeypatch.setenv("ENGRAMVAULT_LLM_MODEL", "gemini-2.5-flash")
    client = mgr.get_llm_client()
    assert client.provider_name == "gemini"
    assert client.api_key == "ev-test-gemini-key"
    assert client.model == "gemini-2.5-flash"
    assert client.is_configured() is True

    # Explicit ENGRAMVAULT_LLM_PROVIDER=ollama resolves to qwen and marks local configured
    monkeypatch.setenv("ENGRAMVAULT_LLM_PROVIDER", "ollama")
    monkeypatch.delenv("ENGRAMVAULT_LLM_API_KEY", raising=False)
    monkeypatch.setenv("ENGRAMVAULT_LLM_MODEL", "qwen2.5:7b")
    ollama_client = mgr.get_llm_client()
    assert ollama_client.provider_name == "qwen"
    assert ollama_client.is_configured() is True


def test_issue72_transient_llm_error_does_not_mark_conversation_enriched(tmp_path: Path):
    db = Database(tmp_path / "enrich_err.db")
    from engramvault.adapters.base import NormalizedConversation, NormalizedMessage

    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Transient Error Chat",
        date="2026-12-31T10:00:00Z",
        external_ref="conv-transient-1",
        messages=[NormalizedMessage(role="user", text="We use SQLite WAL.", ts="2026-12-31T10:00:00Z")],
    )
    db.insert_conversation_with_chunks(conv, [(0, "We use SQLite WAL.", None)])
    assert db.count_unenriched_conversations() == 1

    class _TransientFailProvider:
        provider_name = "openrouter"
        base_url = "https://openrouter.ai/api/v1"
        api_key = "sk-test"
        model = "test-model"
        last_error = "HTTP 503: Service Unavailable"

        def is_configured(self):
            return True

        def generate(self, *args, **kwargs):
            return None

    fake_llm = LLMClient.__new__(LLMClient)
    fake_llm.provider_instance = _TransientFailProvider()
    fake_llm.provider_name = "openrouter"
    fake_llm.base_url = "https://openrouter.ai/api/v1"
    fake_llm.api_key = "sk-test"
    fake_llm.model = "test-model"

    enricher = KnowledgeEnricher(db, llm=fake_llm, delay_between_calls=0.0)
    status = enricher.run_batch()
    assert status["failed"] == 1
    assert db.count_unenriched_conversations() == 1


# --- Issue #73: Watcher .err.txt loop, /api/ingest #65 & basename, adapters, syncers ---


def test_issue73_watcher_does_not_loop_on_err_txt(tmp_path: Path):
    db = Database(tmp_path / "watcher.db")
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    bad_file = incoming / "broken.json"
    bad_file.write_text("{not valid json", encoding="utf-8")

    watcher = DropFolderWatcher(db, incoming_dir=incoming)
    res1 = watcher.scan_once(force_ready=True)
    assert len(res1) == 1 and res1[0]["status"] == "error"
    files_after_1 = sorted(p.name for p in incoming.iterdir())
    assert "broken.json.failed" in files_after_1
    assert any(name.endswith(".err.txt") for name in files_after_1)

    # Subsequent scans must NOT touch .err.txt or .failed
    res2 = watcher.scan_once(force_ready=True)
    assert res2 == []
    assert sorted(p.name for p in incoming.iterdir()) == files_after_1


def test_issue73_api_ingest_respects_issue65_and_preserves_basename(tmp_path: Path):
    db_path = tmp_path / "ingest_api.db"
    app = create_legacy_app(db_path)
    db: Database = app.state.db
    # Configure an LLM explicitly in DB -> #65 must skip heuristic regex extraction on /api/ingest
    db.set_settings({"active_provider": "gemini", "api_key:gemini": "fake-key-123"})

    client = TestClient(app, headers=ADMIN_HEADERS)
    md_bytes = b"User: Possiedo un ThinkPad T14.\n\nAssistant: Ottimo laptop.\n"
    resp = client.post(
        "/api/ingest",
        files={"file": ("my_laptop_notes.md", md_bytes, "text/markdown")},
        data={"provider": "auto"},
    )
    assert resp.status_code == 200
    assert resp.json()["imported"] == 1
    # Filename preserved (not tmpXXXX)
    convs = db.list_conversations()
    assert convs[0]["external_ref"] == "my_laptop_notes.md"
    # Regex extraction skipped because LLM is configured (#65)
    assert db.get_statements() == []


def test_issue73_adapters_and_sync_dry_run_integrity(tmp_path: Path, monkeypatch):
    # 1. Gemini Takeout deterministic external_ref (re-ordering does not collide)
    item_a = {"header": "Gemini Apps", "title": "Prompted Explain SQLite WAL", "description": "WAL mode...", "time": "2026-12-01T10:00:00Z"}
    item_b = {"header": "Gemini Apps", "title": "Prompted Explain Docker Buildx", "description": "Buildx...", "time": "2026-12-02T10:00:00Z"}
    parsed_1 = parse_gemini([item_a, item_b])
    parsed_2 = parse_gemini([item_b, item_a])
    refs_1 = {c.title: c.external_ref for c in parsed_1}
    refs_2 = {c.title: c.external_ref for c in parsed_2}
    assert refs_1 == refs_2
    assert parsed_1[0].messages[0].text == "Explain SQLite WAL"

    # 2. Claude Code session with a `"message": null` line does not drop the whole session
    cc_file = tmp_path / "sess-null.jsonl"
    cc_file.write_text(
        json.dumps({"type": "user", "message": None}) + "\n"
        + json.dumps({"type": "user", "message": {"content": "Hello Claude"}, "timestamp": "2026-12-01T10:00:00Z"}) + "\n",
        encoding="utf-8",
    )
    cc_convs = parse_claude_code(cc_file)
    assert len(cc_convs) == 1 and cc_convs[0].messages[0].text == "Hello Claude"

    # 3. ChatGPT split conversations-*.json ZIP
    chat_zip = tmp_path / "chatgpt_split.zip"
    c1 = [{"id": "c1", "title": "Part 0", "create_time": 1700000000, "messages": [{"role": "user", "text": "Hi 0"}]}]
    c2 = [{"id": "c2", "title": "Part 1", "create_time": 1700000001, "messages": [{"role": "user", "text": "Hi 1"}]}]
    with zipfile.ZipFile(chat_zip, "w") as zf:
        zf.writestr("conversations-000.json", json.dumps(c1))
        zf.writestr("conversations-001.json", json.dumps(c2))
    assert len(parse_chatgpt(chat_zip)) == 2

    # 4. Syncer dry_run must not write state file, and failed remote batch returns status='error'
    proj_dir = tmp_path / "cc_proj"
    (proj_dir / "ignored_proj").mkdir(parents=True)
    (proj_dir / "ignored_proj" / "s1.jsonl").write_text(json.dumps({"type": "user", "content": "hi"}) + "\n")
    (proj_dir / "active_proj").mkdir(parents=True)
    (proj_dir / "active_proj" / "s2.jsonl").write_text(json.dumps({"type": "user", "content": "hello"}) + "\n")
    state_file = tmp_path / "sync_state.json"

    syncer = ClaudeCodeSyncer(
        projects_dir=proj_dir,
        state_file=state_file,
        remote_url="http://example.local:5006",
        exclude_patterns=["*ignored_proj*"],
    )
    dry = syncer.sync(dry_run=True)
    assert dry["status"] == "dry_run" and dry["changed_count"] == 1
    assert not state_file.exists()

    def _fail_post(*args, **kwargs):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr("engramvault.sync.claude_code.post_multipart_file", _fail_post)
    res_err = syncer.sync()
    assert res_err["status"] == "error" and res_err["error_count"] == 1
