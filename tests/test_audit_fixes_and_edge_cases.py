import io
import os
import tempfile
import zipfile
from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from engramvault.adapters.base import safe_extract_zip
from engramvault.config import APP_VERSION
from engramvault.db.engine import Database
from engramvault.db.models import EntityRecord, StatementRecord, ChunkRecord, MessageRecord, ConversationRecord
from engramvault.search.embeddings import EmbeddingEngine, reindex_database_embeddings
from legacy_app_fixture import create_legacy_app as create_app


@pytest.fixture
def temp_db():
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "test_audit.db"
        db = Database(db_path)
        yield db


def test_healthcheck_endpoints(temp_db):
    app = create_app(temp_db.db_path)
    client = TestClient(app)

    # In standard mode
    resp1 = client.get("/health")
    assert resp1.status_code == 200
    assert resp1.json()["status"] == "healthy"
    assert resp1.json()["app_version"] == APP_VERSION

    resp2 = client.get("/api/health")
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "healthy"


def test_healthcheck_accessible_when_web_password_enabled(temp_db, monkeypatch):
    temp_db.set_setting("security_web_password_hash", "pbkdf2_sha256$dummy$dummy")
    app = create_app(temp_db.db_path)
    client = TestClient(app)

    # /api/stats is protected
    resp_stats = client.get("/api/stats")
    assert resp_stats.status_code == 401

    # /health and /api/health remain publicly accessible for Docker HEALTHCHECK
    resp_health = client.get("/health")
    assert resp_health.status_code == 200
    assert resp_health.json()["status"] == "healthy"

    resp_api_health = client.get("/api/health")
    assert resp_api_health.status_code == 200


def test_zip_slip_protection():
    # Construct an in-memory zip archive containing a malicious path traversal entry
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as zf:
        zf.writestr("../../evil.txt", "malicious payload")
    zip_buffer.seek(0)

    with tempfile.TemporaryDirectory() as td:
        target_dir = Path(td) / "extract_dest"
        with zipfile.ZipFile(zip_buffer, "r") as zf:
            with pytest.raises(ValueError, match="path traversal"):
                safe_extract_zip(zf, target_dir)

        # Ensure evil.txt was never written outside target_dir
        assert not (Path(td) / "evil.txt").exists()


def test_web_ui_mutation_allowed_when_only_api_token_active(temp_db):
    # Enable API token requirement but keep Web Password disabled
    temp_db.set_setting("security_api_token_required", "true")
    temp_db.set_setting("security_api_token", "mem_secret_token_123")
    temp_db.set_setting("security_web_password_hash", "")

    app = create_app(temp_db.db_path)
    client = TestClient(app)

    # 1. Direct unauthenticated API mutation without session cookie or token is rejected with 401
    resp_unauth = client.post(
        "/api/statements",
        json={
            "subject": "Audio Interface",
            "predicate": "owned_by_user",
            "object": "Audient iD22",
            "statement_type": "FACT",
        },
    )
    assert resp_unauth.status_code == 401

    # 2. Browser visits "/" dashboard, receives seamless session cookie
    resp_home = client.get("/")
    assert resp_home.status_code == 200
    assert "memoria_session" in client.cookies

    # 3. Subsequent browser mutations with session cookie succeed seamlessly
    resp_stmt = client.post(
        "/api/statements",
        json={
            "subject": "Audio Interface",
            "predicate": "owned_by_user",
            "object": "Audient iD22",
            "statement_type": "FACT",
        },
    )
    assert resp_stmt.status_code == 200
    assert resp_stmt.json()["status"] == "success"

    # 4. Bearer token allows direct API mutations and security configuration
    client_api = TestClient(app)
    resp_sec_auth = client_api.post(
        "/api/security/config",
        json={"api_token_required": True},
        headers={"Authorization": "Bearer mem_secret_token_123"},
    )
    assert resp_sec_auth.status_code == 200


def test_get_statements_limits_and_categories(temp_db):
    # Insert 10 test statements across 2 categories
    e1 = temp_db.upsert_entity("MacBook Pro", "hardware_pc")
    e2 = temp_db.upsert_entity("Audient iD22", "audio_interface")

    for i in range(5):
        s = StatementRecord(
            id=f"stmt-pc-{i}",
            entity_id=e1,
            statement_type="FACT",
            subject="MacBook Pro",
            predicate="cpu_cores",
            object=f"16-{i}",
            author="user",
            valid_from=f"2026-01-0{i+1}T00:00:00Z",
            is_current=1,
        )
        temp_db.insert_statement(s)

    for i in range(5):
        s = StatementRecord(
            id=f"stmt-audio-{i}",
            entity_id=e2,
            statement_type="FACT",
            subject="Audient iD22",
            predicate="preamp_count",
            object=f"2-{i}",
            author="user",
            valid_from=f"2026-02-0{i+1}T00:00:00Z",
            is_current=1,
        )
        temp_db.insert_statement(s)

    # Test limit and offset
    all_stmts = temp_db.get_statements(limit=3, offset=0)
    assert len(all_stmts) == 3

    # Test category filtering
    pc_stmts = temp_db.get_statements(category="hardware_pc")
    assert len(pc_stmts) == 5
    assert all(s["entity_category"] == "hardware_pc" for s in pc_stmts)

    # Test categories list filtering with limit
    filtered_stmts = temp_db.get_statements(categories=["audio_interface"], limit=2)
    assert len(filtered_stmts) == 2
    assert all(s["entity_category"] == "audio_interface" for s in filtered_stmts)


def test_get_entities_with_statements_n_plus_one_resolution(temp_db):
    e1 = temp_db.upsert_entity("Antenna Dipolo", "ham_radio")
    e2 = temp_db.upsert_entity("TDK SA-X", "audiocassette")

    s1 = StatementRecord(
        id="s-ham-1",
        entity_id=e1,
        statement_type="FACT",
        subject="Antenna Dipolo",
        predicate="band",
        object="40m",
        author="user",
        valid_from="2026-03-01T00:00:00Z",
    )
    s2 = StatementRecord(
        id="s-tape-1",
        entity_id=e2,
        statement_type="FACT",
        subject="TDK SA-X",
        predicate="type",
        object="Type II Chrome",
        author="user",
        valid_from="2026-03-02T00:00:00Z",
    )
    temp_db.insert_statement(s1)
    temp_db.insert_statement(s2)

    entities = temp_db.get_entities_with_statements()
    assert len(entities) >= 2
    ham = next(e for e in entities if e["name"] == "Antenna Dipolo")
    tape = next(e for e in entities if e["name"] == "TDK SA-X")

    assert len(ham["statements"]) == 1
    assert ham["statements"][0]["object"] == "40m"
    assert len(tape["statements"]) == 1
    assert tape["statements"][0]["object"] == "Type II Chrome"


def test_batched_reindex_embeddings(temp_db):
    from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
    # Insert conversation with several chunks
    conv = NormalizedConversation(
        assistant="test",
        title="Test Batch Reindex",
        date="2026-01-01T00:00:00Z",
        external_ref="ref-reindex-1",
        messages=[
            NormalizedMessage(role="user", text="Messaggio uno per embedding"),
            NormalizedMessage(role="assistant", text="Risposta due per embedding"),
            NormalizedMessage(role="user", text="Terzo messaggio per testare il batching"),
        ],
    )
    temp_db.insert_conversation_with_chunks(conv, [
        (0, "chunk 0 text", None),
        (1, "chunk 1 text", None),
        (2, "chunk 2 text", None),
        (3, "chunk 3 text", None),
    ])

    engine = EmbeddingEngine(backend="native")
    res = reindex_database_embeddings(temp_db, engine=engine, batch_size=2)
    assert res["status"] == "success"
    assert res["reindexed_chunks"] == 4

    # Verify all chunks now have embedding
    with temp_db.get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        assert count == 4
