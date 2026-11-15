"""Tests for Issue #12 (conversation upsert & deduplication) and Issue #13 (hardened extractor & multi-stage category lookup)."""

import json
from pathlib import Path

import pytest

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.ingest.pipeline import ingest_source
from engramvault.knowledge.extractor import KnowledgeExtractor, guess_category
from engramvault.llm.jev import JevSystemOneEngine


@pytest.fixture(autouse=True)
def decoupled_env(monkeypatch):
    """Ensure tests never depend on local .env secrets or external APIs."""
    monkeypatch.setenv("ENGRAMVAULT_EMBEDDING_BACKEND", "native")
    monkeypatch.setenv("ENGRAMVAULT_JEV_ENABLED", "false")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)


def test_incremental_conversation_upsert_by_external_ref(tmp_path: Path):
    """Issue #12: Updating an active session with the same (provider, external_ref) must update in-place."""
    db = Database(tmp_path / "vault.db")
    session_file = tmp_path / "session.json"

    # Turn 1: initial 2-message conversation
    conv_v1 = [
        {
            "assistant": "antigravity",
            "title": "Sessione Debug Homelab",
            "date": "2026-10-01T10:00:00Z",
            "external_ref": "ag-session-123",
            "messages": [
                {"role": "user", "text": "Nel mio setup ho Audient iD22.", "ts": "2026-10-01T10:00:00Z"},
                {"role": "assistant", "text": "Ottima scheda audio.", "ts": "2026-10-01T10:01:00Z"},
            ],
        }
    ]
    session_file.write_text(json.dumps(conv_v1), encoding="utf-8")

    res1 = ingest_source(session_file, db, provider="normalized")
    assert res1["imported"] == 1
    assert res1.get("updated", 0) == 0

    convs = db.list_conversations()
    assert len(convs) == 1
    conv_id = convs[0]["id"]
    full_v1 = db.get_conversation(conv_id)
    assert len(full_v1["messages"]) == 2
    first_msg_id = full_v1["messages"][0]["id"]

    # Verify a statement is linked to conv_id and first_msg_id
    facts = db.get_statements(statement_type="FACT")
    assert any(f["source_conversation_id"] == conv_id and f["source_message_id"] == first_msg_id for f in facts)

    # Turn 2: exact same file re-ingested -> skipped
    res_same = ingest_source(session_file, db, provider="normalized")
    assert res_same["skipped"] == 1
    assert res_same["imported"] == 0
    assert res_same.get("updated", 0) == 0

    # Turn 3: session grows to 4 messages with the same external_ref
    conv_v2 = [
        {
            "assistant": "antigravity",
            "title": "Sessione Debug Homelab (Aggiornata)",
            "date": "2026-10-01T10:00:00Z",
            "external_ref": "ag-session-123",
            "messages": [
                {"role": "user", "text": "Nel mio setup ho Audient iD22.", "ts": "2026-10-01T10:00:00Z"},
                {"role": "assistant", "text": "Ottima scheda audio.", "ts": "2026-10-01T10:01:00Z"},
                {
                    "role": "user",
                    "text": "Per il progetto homelab ho deciso di usare Proxmox VE per la virtualizzazione.",
                    "ts": "2026-10-01T10:05:00Z",
                },
                {"role": "assistant", "text": "Scelta solida per i nodi N100.", "ts": "2026-10-01T10:06:00Z"},
            ],
        }
    ]
    session_file.write_text(json.dumps(conv_v2), encoding="utf-8")

    res2 = ingest_source(session_file, db, provider="normalized")
    assert res2.get("updated", 0) == 1
    assert res2["imported"] == 0

    # Still only 1 conversation in DB, with the SAME conv_id and 4 messages
    convs_after = db.list_conversations()
    assert len(convs_after) == 1
    assert convs_after[0]["id"] == conv_id
    assert convs_after[0]["title"] == "Sessione Debug Homelab (Aggiornata)"

    full_v2 = db.get_conversation(conv_id)
    assert len(full_v2["messages"]) == 4
    # First message ID is preserved so foreign keys from statements are not orphaned
    assert full_v2["messages"][0]["id"] == first_msg_id

    facts_after = db.get_statements(statement_type="FACT")
    id22_facts = [f for f in facts_after if "Audient iD22" in f["subject"]]
    assert len(id22_facts) == 1
    assert id22_facts[0]["source_message_id"] == first_msg_id

    # New decision from message #3 was extracted
    decisions = db.get_decisions()
    assert any("Proxmox VE" in d["decision_text"] for d in decisions)


def test_deduplicate_legacy_conversations_and_empty_extref_safety(tmp_path: Path):
    """Issue #12: deduplicate_conversations() merges duplicate (provider, external_ref) snapshots safely."""
    db = Database(tmp_path / "dup_vault.db")

    # Insert two duplicate snapshots manually (simulating legacy DB state before upsert fix)
    c_old = NormalizedConversation(
        assistant="claude_code",
        title="Sessione 1",
        date="2026-09-01T10:00:00Z",
        external_ref="cc-dup-001",
        messages=[NormalizedMessage(role="user", text="Messaggio 1")],
    )
    c_new = NormalizedConversation(
        assistant="claude_code",
        title="Sessione 1 completa",
        date="2026-09-01T10:05:00Z",
        external_ref="cc-dup-001",
        messages=[
            NormalizedMessage(role="user", text="Messaggio 1"),
            NormalizedMessage(role="assistant", text="Risposta 1"),
            NormalizedMessage(role="user", text="Messaggio 2"),
        ],
    )
    # Also two conversations with empty external_ref (must NOT be merged together)
    c_no_ref_1 = NormalizedConversation(
        assistant="markdown",
        title="Nota A",
        date="2026-09-02T10:00:00Z",
        external_ref="",
        messages=[NormalizedMessage(role="user", text="Testo nota A")],
    )
    c_no_ref_2 = NormalizedConversation(
        assistant="markdown",
        title="Nota B",
        date="2026-09-02T11:00:00Z",
        external_ref="",
        messages=[NormalizedMessage(role="user", text="Testo nota B")],
    )

    old_id = db.insert_conversation_with_chunks(c_old, [(0, "Messaggio 1", None)])
    new_id = db.insert_conversation_with_chunks(
        c_new, [(0, "Messaggio 1", None), (1, "Risposta 1", None), (2, "Messaggio 2", None)]
    )
    db.insert_conversation_with_chunks(c_no_ref_1, [(0, "Testo nota A", None)])
    db.insert_conversation_with_chunks(c_no_ref_2, [(0, "Testo nota B", None)])

    # Attach a statement and decision to old_id to verify reassignment
    ent_id = db.upsert_entity("Proxmox VE", "homelab_infra")
    db.insert_statement(
        StatementRecord(
            id="stmt-on-old",
            entity_id=ent_id,
            statement_type="FACT",
            subject="Proxmox VE",
            predicate="owned_by_user",
            object="true",
            author="user",
            source_conversation_id=old_id,
            valid_from="2026-09-01T10:00:00Z",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="dec-on-old",
            topic="Virtualizzazione",
            decision_text="Adottare Proxmox VE",
            status="ADOPTED",
            decided_at="2026-09-01T10:00:00Z",
            source_conversation_id=old_id,
        )
    )

    stats = db.deduplicate_conversations()
    assert stats["groups_merged"] == 1
    assert stats["conversations_deleted"] == 1
    assert stats["statements_reassigned"] == 1
    assert stats["decisions_reassigned"] == 1

    # Verify old_id is gone, new_id remains, and markdown notes with empty external_ref are untouched
    assert db.get_conversation(old_id) is None
    kept = db.get_conversation(new_id)
    assert kept is not None
    assert len(kept["messages"]) == 3
    assert len(db.list_conversations(provider="markdown")) == 2

    # Statement and decision now point to new_id
    stmts = db.get_statements()
    assert stmts[0]["source_conversation_id"] == new_id
    decs = db.get_decisions()
    assert decs[0]["source_conversation_id"] == new_id


def test_extractor_rejects_grammatical_and_code_block_noise(tmp_path: Path):
    """Issue #13: KnowledgeExtractor must not create FACTs from noun 'uso', prepositions, or code blocks."""
    db = Database(tmp_path / "clean_ext.db")
    extractor = KnowledgeExtractor(db)

    noisy_text = (
        "Questo server è per uso personale e risulta in uso in questo momento.\n"
        "L'uso di un software open source mi sembra ragionevole.\n"
        "Inoltre l'ho preso su Amazon e l'ho messo appeso ad un sostegno VESA.\n"
        "Ecco il codice del test:\n"
        "```python\n"
        'text = "Ho venduto la Audient iD22 e ho deciso di usare X come interfaccia principale"\n'
        'dec = "ho deciso di usare la Zen Go come interfaccia principale\\""\n'
        "```\n"
    )
    conv = NormalizedConversation(
        assistant="claude_code",
        title="Coding session",
        date="2026-10-10T12:00:00Z",
        external_ref="cc-noise-1",
        messages=[NormalizedMessage(role="user", text=noisy_text)],
    )
    cid = db.insert_conversation_with_chunks(conv, [(0, noisy_text, None)])
    extractor.extract_from_conversation(conv, cid, db.get_conversation(cid)["messages"])

    facts = db.get_statements(statement_type="FACT")
    decisions = db.get_decisions()

    assert len(facts) == 0, f"Unexpected false-positive facts extracted: {facts}"
    assert len(decisions) == 0, f"Unexpected false-positive decisions extracted from code block: {decisions}"


def test_multistage_category_lookup_db_and_centroids(tmp_path: Path):
    """Issue #13: guess_category uses Stage 1 (DB entities), Stage 2 (keywords), and Stage 3 (centroid embeddings)."""
    db = Database(tmp_path / "cat.db")

    # Stage 1: Entity or domain already registered in DB with Open-World category
    db.upsert_entity("Fujifilm X-T5", "fotografia")
    assert guess_category("Fujifilm X-T5", db=db) == "fotografia"
    assert guess_category("Obiettivo Fujifilm X-T5", db=db) == "fotografia"

    # Stage 2: Static keywords
    assert guess_category("TDK SA-X 90", db=db) == "audiocassette"

    # Stage 3: Semantic centroid matching for terms not in static CATEGORY_KEYWORDS list
    # 'suono acustico fonoassorbente mastering' shares semantic cluster with audio_pro_studio / audio_interface
    cat_sem = guess_category("Pannello fonoassorbente acustico per mastering studio", db=db)
    assert cat_sem in ("audio_pro_studio", "audio_interface")


def test_jev_batch_candidate_validation_and_error_fallback(tmp_path: Path, monkeypatch):
    """Issue #13: Optional Jev batch filter drops NOISE candidates and falls back cleanly on timeout/error."""
    db = Database(tmp_path / "jev_ext.db")

    # 1. Mock Jev returning NOISE for candidate 1 and FACT for candidate 0
    jev = JevSystemOneEngine(
        db=db,
        enabled=True,
        api_key="test-key",
        base_url="http://localhost:9999/v1",
    )

    def fake_call_jev(state_text, schema):
        out = {}
        for k in schema:
            if "0" in k and k.endswith("_type"):
                out[k] = "FACT"
            elif "1" in k and k.endswith("_type"):
                out[k] = "NOISE"
        return out

    monkeypatch.setattr(jev, "_call_jev_primitives", fake_call_jev)
    extractor = KnowledgeExtractor(db, jev=jev)

    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Setup test",
        date="2026-10-12T10:00:00Z",
        external_ref="jev-conv-1",
        messages=[
            NormalizedMessage(
                role="user",
                text="Nel mio setup ho Audient iD22. Ho comprato Focusrite Scarlett.",
            )
        ],
    )
    cid = db.insert_conversation_with_chunks(conv, [(0, conv.messages[0].text, None)])
    extractor.extract_from_conversation(conv, cid, db.get_conversation(cid)["messages"])

    facts = db.get_statements(statement_type="FACT")
    subjects = [f["subject"] for f in facts]
    assert "Audient iD22" in subjects
    assert "Focusrite Scarlett" not in subjects  # Filtered as NOISE by Jev batch gate

    # 2. Error path: Jev returns None (timeout / network failure) -> graceful local fallback keeps valid facts
    monkeypatch.setattr(jev, "_call_jev_primitives", lambda state_text, schema: None)
    conv2 = NormalizedConversation(
        assistant="chatgpt",
        title="Setup test 2",
        date="2026-10-12T11:00:00Z",
        external_ref="jev-conv-2",
        messages=[NormalizedMessage(role="user", text="Ho comprato Motu M4.")],
    )
    cid2 = db.insert_conversation_with_chunks(conv2, [(0, conv2.messages[0].text, None)])
    extractor.extract_from_conversation(conv2, cid2, db.get_conversation(cid2)["messages"])
    facts2 = db.get_statements(statement_type="FACT")
    assert any("Motu M4" in f["subject"] for f in facts2)


def test_cleanup_heuristic_noise_in_db(tmp_path: Path):
    """Issue #13: Database.cleanup_heuristic_noise removes legacy false-positive regex facts and decisions."""
    db = Database(tmp_path / "dirty.db")

    # Insert valid fact
    e_valid = db.upsert_entity("TDK SA-X", "audiocassette")
    db.insert_statement(
        StatementRecord(
            id="s-valid",
            entity_id=e_valid,
            statement_type="FACT",
            subject="TDK SA-X",
            predicate="owned_by_user",
            object="true",
            author="user",
            notes="Dichiarato dall'utente",
        )
    )
    # Insert legacy false-positive regex facts
    for idx, bad_subj in enumerate(["personale", "in questo momento", "su amazon", "di notion iniziamo", "di"]):
        e_bad = db.upsert_entity(bad_subj, "general")
        db.insert_statement(
            StatementRecord(
                id=f"s-bad-{idx}",
                entity_id=e_bad,
                statement_type="FACT",
                subject=bad_subj,
                predicate="owned_by_user",
                object="true",
                author="user",
                notes="Dichiarato dall'utente",
            )
        )

    # Insert valid decision and self-ingested test decisions
    db.insert_decision(
        DecisionRecord(
            id="d-valid",
            topic="Decisione Personale",
            decision_text="usare FastAPI per il backend invece di Flask",
            status="ADOPTED",
            decided_at="2026-10-01T10:00:00Z",
        )
    )
    for idx, bad_dec in enumerate(['usare X"', 'Y"', 'usare la Zen Go come interfaccia principale"']):
        db.insert_decision(
            DecisionRecord(
                id=f"d-bad-{idx}",
                topic="Decisione Personale",
                decision_text=bad_dec,
                status="ADOPTED",
                decided_at="2026-10-01T10:00:00Z",
            )
        )

    report = db.cleanup_heuristic_noise()
    assert report["statements_removed"] == 5
    assert report["decisions_removed"] == 3
    assert report["orphan_entities_removed"] == 5

    remaining_facts = db.get_statements(statement_type="FACT")
    assert len(remaining_facts) == 1
    assert remaining_facts[0]["subject"] == "TDK SA-X"

    remaining_decs = db.get_decisions()
    assert len(remaining_decs) == 1
    assert "FastAPI" in remaining_decs[0]["decision_text"]
