"""Regression tests for Fase 1 semantic hygiene issues (#61, #62, #63, #65)."""

from pathlib import Path
from unittest.mock import MagicMock

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.ingest.pipeline import ingest_source
from engramvault.knowledge.enricher import KnowledgeEnricher, is_valid_claim_candidate
from engramvault.knowledge.extractor import KnowledgeExtractor
from engramvault.knowledge.taxonomy import DEFAULT_CATEGORY_KEYWORDS, load_taxonomy
from engramvault.mcp.schemas import MCP_INSTRUCTIONS

# --- Issue #63: No unrelated backfill when query is provided ---


def test_context_query_does_not_backfill_unrelated_facts_or_decisions(tmp_path: Path):
    db = Database(tmp_path / "ctx_no_backfill.db")

    e_ev = db.upsert_entity("EngramVault", "project")
    db.insert_statement(
        StatementRecord(
            id="f-ev",
            entity_id=e_ev,
            statement_type="FACT",
            subject="EngramVault",
            predicate="uses",
            object="SQLite",
            author="user",
            verification_status="USER_CONFIRMED",
            is_current=1,
        )
    )
    e_car = db.upsert_entity("Opel Corsa-e", "personal_life")
    db.insert_statement(
        StatementRecord(
            id="f-car",
            entity_id=e_car,
            statement_type="FACT",
            subject="Opel Corsa-e",
            predicate="owned_by_user",
            object="true",
            author="user",
            verification_status="USER_CONFIRMED",
            is_current=1,
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-unrelated",
            topic="Fitness",
            decision_text="Correre 3 volte a settimana",
            status="ADOPTED",
            verification_status="USER_CONFIRMED",
            decided_at="2026-10-01T10:00:00Z",
        )
    )

    ctx = db.build_agent_context(query="EngramVault", max_facts=50, max_decisions=20)
    fact_subjects = {f["subject"] for f in ctx["facts"]}
    assert fact_subjects == {"EngramVault"}
    assert "Opel Corsa-e" not in fact_subjects
    assert ctx["decisions_count"] == 0

    ctx_miss = db.build_agent_context(query="NonExistentTopicXYZ")
    assert ctx_miss["facts_count"] == 0
    assert ctx_miss["decisions_count"] == 0

    # Without query, general profile still returns all trusted facts & decisions
    ctx_all = db.build_agent_context(max_facts=50, max_decisions=20)
    assert ctx_all["facts_count"] == 2
    assert ctx_all["decisions_count"] == 1


# --- Issue #65: Regex extraction disabled when LLM configured, otherwise PENDING ---


def test_heuristic_extractor_defaults_to_pending(tmp_path: Path):
    db = Database(tmp_path / "heur_pending.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Setup chat",
        date="2026-12-30T10:00:00Z",
        external_ref="heur-1",
        messages=[
            NormalizedMessage(
                role="user",
                text="Ho comprato un ThinkPad T14 e ho deciso di usare SQLite per il progetto.",
                ts="2026-12-30T10:00:00Z",
            )
        ],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [])
    conv_rec = db.get_conversation(conv_id)
    KnowledgeExtractor(db).extract_from_conversation(conv, conv_id, conv_rec["messages"])

    stmts = db.get_statements()
    decs = db.get_decisions()
    assert stmts, "Expected heuristic fact extraction when run directly"
    assert all(s["verification_status"] == "PENDING" for s in stmts)
    assert decs, "Expected heuristic decision extraction when run directly"
    assert all(d["verification_status"] == "PENDING" for d in decs)


def test_ingest_skips_regex_when_llm_configured_and_uses_pending_offline(tmp_path: Path):
    md_file = tmp_path / "chat.md"
    md_file.write_text(
        "# Dev chat\n\n**User:** Ho comprato un ThinkPad T14 e ho deciso di usare SQLite per il backend.\n",
        encoding="utf-8",
    )

    # 1. Offline (no LLM configured): regex runs but inserts only PENDING
    db_offline = Database(tmp_path / "offline.db")
    ingest_source(md_file, db_offline)
    stmts_off = db_offline.get_statements()
    assert stmts_off and all(s["verification_status"] == "PENDING" for s in stmts_off)
    assert db_offline.build_agent_context()["facts_count"] == 0

    # 2. LLM configured: regex extraction is skipped during ingest
    db_llm = Database(tmp_path / "with_llm.db")
    db_llm.set_setting("active_provider", "openai")
    db_llm.set_setting("api_key:openai", "sk-test-configured-key")
    ingest_source(md_file, db_llm)
    assert db_llm.get_statements() == []
    assert db_llm.get_decisions() == []


def test_enricher_does_not_fallback_to_regex_when_llm_configured(tmp_path: Path):
    db = Database(tmp_path / "enrich_no_regex.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Chat",
        date="2026-12-30T10:00:00Z",
        external_ref="enr-1",
        messages=[
            NormalizedMessage(
                role="user",
                text="Ho comprato un ThinkPad T14 e ho deciso di usare SQLite.",
                ts="2026-12-30T10:00:00Z",
            )
        ],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [])

    mock_llm = MagicMock()
    mock_llm.is_configured.return_value = True
    mock_llm.model = "mock-llm"
    mock_llm.chat_completion.return_value = None  # Non-fatal empty response

    enricher = KnowledgeEnricher(db, llm=mock_llm, delay_between_calls=0.0)
    enricher._enrich_single_conversation(conv_id, "Chat", "mock-llm")

    assert db.get_statements() == []
    assert db.get_decisions() == []


# --- Issue #61: Remove hardcoded legacy audio/personal assumptions ---


def test_feature_category_not_remapped_to_audio_interface(tmp_path: Path):
    db = Database(tmp_path / "cat_feature.db")
    eid = db.upsert_entity("Dark Mode", "feature")
    with db.get_connection() as conn:
        row = conn.execute("SELECT category FROM entities WHERE id = ?", (eid,)).fetchone()
    assert row["category"] == "feature"


def test_default_taxonomy_is_generic_and_example_loads_niche_domains():
    assert "audiocassette" not in DEFAULT_CATEGORY_KEYWORDS
    assert "hardware_deck" not in DEFAULT_CATEGORY_KEYWORDS
    assert "di Gas" not in MCP_INSTRUCTIONS

    example_path = Path(__file__).resolve().parent.parent / "examples" / "taxonomy.homelab-audio.json"
    loaded = load_taxonomy(path=example_path)
    assert "audiocassette" in loaded["category_keywords"]
    assert "ham_radio" in loaded["category_keywords"]


def test_extractor_does_not_emit_legacy_regex_assistant_claims(tmp_path: Path):
    db = Database(tmp_path / "no_regex_claims.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Audio",
        date="2026-12-30T10:00:00Z",
        external_ref="no-claim-1",
        messages=[
            NormalizedMessage(
                role="assistant",
                text="La TDK SA-X è ottima per il rock e la Zen Go ha convertitori eccellenti.",
                ts="2026-12-30T10:00:00Z",
            )
        ],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [])
    conv_rec = db.get_conversation(conv_id)
    KnowledgeExtractor(db).extract_from_conversation(conv, conv_id, conv_rec["messages"])
    assert db.get_statements(statement_type="CLAIM") == []


# --- Issue #62: Selective AI-driven CLAIM filtering & entity-grounding ---


def test_claim_candidate_filter_rejects_banal_and_accepts_concrete():
    assert is_valid_claim_candidate("Docker", "usa container per isolare le applicazioni") is False
    assert is_valid_claim_candidate("Python", "è un linguaggio interpretato ad alto livello") is False
    assert is_valid_claim_candidate("backup", "fai backup regolari dei tuoi dati") is False
    assert is_valid_claim_candidate("containers", "aiutano a distribuire app facilmente") is False
    assert is_valid_claim_candidate("TDK SA-X", "ottima") is False  # too short

    assert is_valid_claim_candidate("TDK SA-X", "nastro Avilyn Type II gestisce picchi a +4dB sul rock") is True
    assert is_valid_claim_candidate("ThinkPad T14 Gen 2", "psmouse.synaptics_intertouch=1 non funziona su AMD i2c_piix4") is True
    assert is_valid_claim_candidate("Audient iD24", "supporta espansione ADAT ottica fino a 8 canali") is True


def test_enricher_filters_banal_claims_and_deduplicates_concrete(tmp_path: Path):
    db = Database(tmp_path / "enrich_claims.db")
    conv = NormalizedConversation(
        assistant="chatgpt",
        title="Hardware quirks",
        date="2026-12-30T10:00:00Z",
        external_ref="enr-claims-1",
        messages=[
            NormalizedMessage(
                role="assistant",
                text="ThinkPad T14 Gen 2 ha un limite noto su psmouse.synaptics_intertouch=1 con AMD i2c_piix4.",
                ts="2026-12-30T10:00:00Z",
            )
        ],
    )
    conv_id = db.insert_conversation_with_chunks(conv, [])
    conv_rec = db.get_conversation(conv_id)

    enricher = KnowledgeEnricher(db, delay_between_calls=0.0)
    parsed = {
        "claims": [
            {"subject": "Docker", "predicate": "feature", "object": "usa container per eseguire servizi isolati"},
            {"subject": "Python", "predicate": "feature", "object": "è un linguaggio interpretato molto diffuso"},
            {
                "subject": "ThinkPad T14 Gen 2",
                "predicate": "quirk",
                "object": "psmouse.synaptics_intertouch=1 non funziona su AMD i2c_piix4",
            },
            {
                "subject": "ThinkPad T14 Gen 2",
                "predicate": "quirk",
                "object": "psmouse.synaptics_intertouch=1 non funziona su AMD i2c_piix4",
            },
        ]
    }
    inserted = enricher._ingest_llm_claims(parsed, {"thinkpad t14 gen 2": "hardware_pc"}, conv_rec, conv_id, "test-llm")
    assert inserted == 2  # both concrete claims processed, deduplicated at DB level
    claims = db.get_statements(statement_type="CLAIM")
    assert len(claims) == 1
    assert claims[0]["subject"] == "ThinkPad T14 Gen 2"
