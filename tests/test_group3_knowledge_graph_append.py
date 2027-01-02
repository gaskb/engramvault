"""Regression & feature tests for Group 3: #74 (DB/graph/embeddings), #75 (enricher/context/ask/reranker), #54 (append/excerpts)."""

import json
from unittest.mock import patch

import pytest

from engramvault.adapters.base import NormalizedConversation, NormalizedMessage
from engramvault.db.engine import Database
from engramvault.db.models import DecisionRecord, RelationRecord, StatementRecord
from engramvault.ingest.pipeline import ingest_source
from engramvault.knowledge.enricher import KnowledgeEnricher
from engramvault.knowledge.query_planner import QueryPlanner
from engramvault.llm.client import LLMClient
from engramvault.llm.jev import JevSystemOneEngine
from engramvault.search.embeddings import EmbeddingEngine
from engramvault.search.reindex import index_status


# ---------------------------------------------------------------------------
# Issue #74: DB stats, orphan cleanup, merge_entities dedup, stale embeddings
# ---------------------------------------------------------------------------


def test_stats_relations_and_orphan_cleanup_preserve_object_entity_targets(tmp_path):
    db = Database(tmp_path / "vault.db")
    src_id = db.upsert_entity("EngramVault", "project")
    tgt_id = db.upsert_entity("Proxmox VE", "homelab_infra")
    orphan_id = db.upsert_entity("UnusedOrphan", "general")

    # Relation where tgt_id appears ONLY as object_entity_id
    rel_id = db.insert_relation(
        RelationRecord(id="rel-1", from_entity_id=src_id, to_entity_id=tgt_id, relation_type="runs_on"),
        verification_status="USER_CONFIRMED",
    )
    # Rejected relation should NOT be counted in stats["relations"]
    db.insert_relation(
        RelationRecord(id="rel-rej", from_entity_id=src_id, to_entity_id=tgt_id, relation_type="depends_on"),
        verification_status="REJECTED",
    )

    stats = db.get_stats()
    assert stats["relations"] == 1

    cleanup = db.cleanup_heuristic_noise()
    assert cleanup["orphan_entities_removed"] == 1

    entity_ids = {e["id"] for e in db.get_entities()}
    assert src_id in entity_ids
    assert tgt_id in entity_ids
    assert orphan_id not in entity_ids
    assert rel_id


def test_merge_entities_preserves_verified_edges_and_scopes_dedup(tmp_path):
    db = Database(tmp_path / "merge.db")
    pve_old = db.upsert_entity("pve", "homelab_infra")
    pve_new = db.upsert_entity("Proxmox VE", "homelab_infra")
    docker = db.upsert_entity("Docker", "homelab_infra")
    other_a = db.upsert_entity("RouterA", "homelab_infra")
    other_b = db.upsert_entity("SwitchB", "homelab_infra")

    # PENDING edge has lexicographically smaller UUID than USER_CONFIRMED edge
    db.insert_relation(
        RelationRecord(id="0000-pending", from_entity_id=pve_old, to_entity_id=docker, relation_type="runs_on"),
        verification_status="PENDING",
        author="assistant",
    )
    db.insert_relation(
        RelationRecord(id="zzzz-confirmed", from_entity_id=pve_new, to_entity_id=docker, relation_type="runs_on"),
        verification_status="USER_CONFIRMED",
        author="user",
    )
    # Unrelated duplicate pair on other entities must NOT be touched by merging pve -> Proxmox VE
    db.insert_statement(
        StatementRecord(
            id="other-edge-1",
            entity_id=other_a,
            object_entity_id=other_b,
            statement_type="FACT",
            subject="RouterA",
            predicate="connected_to",
            object="SwitchB",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="other-edge-2",
            entity_id=other_a,
            object_entity_id=other_b,
            statement_type="FACT",
            subject="RouterA",
            predicate="connected_to",
            object="SwitchB",
            author="assistant",
            verification_status="PENDING",
        )
    )
    # Scalar statement on source entity to verify embedding invalidation after subject rename
    stmt_id = db.insert_statement(
        StatementRecord(
            id="stmt-pve",
            entity_id=pve_old,
            statement_type="FACT",
            subject="pve",
            predicate="ip_address",
            object="192.168.1.220",
            author="user",
        )
    )

    db.merge_entities(pve_old, pve_new)

    with db.get_connection() as conn:
        merged_edges = conn.execute(
            "SELECT id, verification_status FROM statements WHERE entity_id = ? AND object_entity_id = ?",
            (pve_new, docker),
        ).fetchall()
        assert len(merged_edges) == 1
        assert merged_edges[0]["id"] == "zzzz-confirmed"
        assert merged_edges[0]["verification_status"] == "USER_CONFIRMED"

        # Unrelated entities' edges were untouched
        unrelated_edges = conn.execute(
            "SELECT id FROM statements WHERE entity_id = ? AND object_entity_id = ?",
            (other_a, other_b),
        ).fetchall()
        assert len(unrelated_edges) == 2

        # Renamed statement embedding invalidated
        moved_stmt = conn.execute(
            "SELECT subject, embedding, embedding_space_id FROM statements WHERE id = ?",
            (stmt_id,),
        ).fetchone()
        assert moved_stmt["subject"] == "Proxmox VE"
        assert moved_stmt["embedding"] is None
        assert moved_stmt["embedding_space_id"] is None


def test_stale_embeddings_invalidated_fts5_guards_and_index_status(tmp_path):
    db = Database(tmp_path / "emb.db")
    stmt_id = db.insert_statement(
        StatementRecord(
            id="s1",
            entity_id=None,
            statement_type="FACT",
            subject="NAS",
            predicate="capacity",
            object="16TB",
            author="assistant",
            verification_status="PENDING",
            notes="Initial note",
        )
    )
    dec_id = db.insert_decision(
        DecisionRecord(
            id="d1",
            topic="Storage",
            decision_text="Use ZFS mirror",
            author="assistant",
            verification_status="PENDING",
        )
    )

    with db.get_connection() as conn:
        s_before = conn.execute("SELECT embedding FROM statements WHERE id = ?", (stmt_id,)).fetchone()["embedding"]
        d_before = conn.execute("SELECT embedding FROM decisions WHERE id = ?", (dec_id,)).fetchone()["embedding"]
        assert s_before is not None
        assert d_before is not None

        # Verify FTS5 update triggers include WHEN guards (migration v8)
        s_trig = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='statements_au'"
        ).fetchone()["sql"]
        d_trig = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='decisions_au'"
        ).fetchone()["sql"]
        assert "WHEN" in s_trig.upper()
        assert "WHEN" in d_trig.upper()

    # Updating notes/decision_text recomputes embedding
    assert db.update_statement(stmt_id, notes="Updated ZFS note")
    assert db.update_decision(dec_id, decision_text="Use ZFS RAIDZ2 with 4 disks")
    with db.get_connection() as conn:
        s_after = conn.execute("SELECT embedding FROM statements WHERE id = ?", (stmt_id,)).fetchone()["embedding"]
        d_after = conn.execute("SELECT embedding FROM decisions WHERE id = ?", (dec_id,)).fetchone()["embedding"]
        assert s_after != s_before
        assert d_after != d_before

    # Review queue edit invalidates stale embedding
    db.verification.review("statement", stmt_id, "edit", value="32TB")
    db.verification.review("decision", dec_id, "edit", value="Use TrueNAS Scale")
    with db.get_connection() as conn:
        assert conn.execute("SELECT embedding FROM statements WHERE id = ?", (stmt_id,)).fetchone()["embedding"] is None
        assert conn.execute("SELECT embedding FROM decisions WHERE id = ?", (dec_id,)).fetchone()["embedding"] is None

    # index_status exposes knowledge layer counts alongside chunks
    eng = EmbeddingEngine(backend="native")
    status = index_status(db, eng)
    assert "knowledge" in status
    assert status["knowledge"]["statements"]["total"] == 1
    assert status["knowledge"]["statements"]["missing"] == 1
    assert status["knowledge"]["decisions"]["total"] == 1
    assert status["knowledge"]["decisions"]["missing"] == 1


# ---------------------------------------------------------------------------
# Issue #75: Enricher dedup, /context categories, /ask Core Memory Blocks,
#            structured filtering, Jev reranker keys
# ---------------------------------------------------------------------------


def test_enricher_deduplicates_repeated_facts_and_decisions(tmp_path):
    db = Database(tmp_path / "enrich.db")
    enricher = KnowledgeEnricher(db=db, llm=LLMClient(provider=""))

    conv1 = NormalizedConversation(
        assistant="chatgpt",
        title="Setup 1",
        date="2026-01-01",
        external_ref="c1",
        messages=[NormalizedMessage(role="user", text="I run Proxmox on my Minisforum N100.")],
    )
    conv2 = NormalizedConversation(
        assistant="chatgpt",
        title="Setup 2",
        date="2026-01-02",
        external_ref="c2",
        messages=[NormalizedMessage(role="user", text="Again, I run Proxmox on my Minisforum N100.")],
    )
    cid1 = db.insert_conversation_with_chunks(conv1, [(0, conv1.messages[0].text, None)])
    cid2 = db.insert_conversation_with_chunks(conv2, [(0, conv2.messages[0].text, None)])
    rec1 = db.get_conversation(cid1)
    rec2 = db.get_conversation(cid2)

    parsed = {
        "facts": [
            {"subject": "Proxmox", "predicate": "runs_on", "object": "Minisforum N100", "notes": "Homelab host"}
        ],
        "decisions": [
            {"topic": "Hypervisor", "decision": "Use Proxmox VE for homelab containers", "status": "ADOPTED"}
        ],
    }
    c1_f = enricher._ingest_llm_facts(parsed, {"proxmox": "homelab_infra"}, rec1, cid1, "test-model")
    c2_f = enricher._ingest_llm_facts(parsed, {"proxmox": "homelab_infra"}, rec2, cid2, "test-model")
    c1_d = enricher._ingest_llm_decisions(parsed, rec1, cid1)
    c2_d = enricher._ingest_llm_decisions(parsed, rec2, cid2)

    assert c1_f == 1 and c2_f == 0
    assert c1_d == 1 and c2_d == 0
    assert len(db.get_statements()) == 1
    assert len(db.get_decisions()) == 1


def test_context_category_filter_uses_taxonomy_and_never_backfills_unrelated(tmp_path):
    db = Database(tmp_path / "ctx.db")
    db.insert_decision(
        DecisionRecord(
            id="dec-homelab",
            topic="Hypervisor",
            decision_text="Migrate containers to Proxmox VE with ZFS",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="dec-life",
            topic="Vacanza",
            decision_text="Prenotare hotel al mare ad agosto",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )

    homelab_ctx = db.build_agent_context(categories="homelab_infra")
    assert [d["id"] for d in homelab_ctx["decisions"]] == ["dec-homelab"]

    empty_ctx = db.build_agent_context(categories="quantum_physics")
    assert empty_ctx["decisions"] == []


def test_ask_includes_core_memory_blocks_and_structured_filters_query(tmp_path):
    db = Database(tmp_path / "ask.db")
    db.create_memory_block(
        label="homelab_rules",
        title="Homelab Conventions",
        content="Primary server IP is 192.168.1.220 running Docker Compose.",
        category="homelab_infra",
    )
    db.insert_statement(
        StatementRecord(
            id="s-ip",
            entity_id=db.upsert_entity("Homelab Server", "homelab_infra"),
            statement_type="FACT",
            subject="Homelab Server",
            predicate="ip_address",
            object="192.168.1.220",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_statement(
        StatementRecord(
            id="s-rej",
            entity_id=None,
            statement_type="FACT",
            subject="Homelab Server",
            predicate="ip_address",
            object="10.0.0.99",
            author="assistant",
            verification_status="REJECTED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-docker",
            topic="Docker",
            decision_text="Use immutable SemVer tags",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-rej",
            topic="Docker",
            decision_text="Use latest tag only",
            author="assistant",
            verification_status="REJECTED",
        )
    )
    db.insert_decision(
        DecisionRecord(
            id="d-other",
            topic="Cooking",
            decision_text="Buy olive oil",
            author="user",
            verification_status="USER_CONFIRMED",
        )
    )

    planner = QueryPlanner(db, llm=LLMClient(provider=""))
    with patch.object(planner.llm, "is_configured", return_value=False):
        synth = planner.execute_synthetic("What is the Homelab Server IP?")
    cites = {r["citation"] for r in synth["evidence"]}
    assert any(c.startswith("memory_block:") for c in cites)
    assert "192.168.1.220" in synth["answer"]

    # Structured mode filters by query and excludes REJECTED across facts & decisions
    struct_facts = planner.execute_structured("Homelab Server ip_address")
    assert [f["id"] for f in struct_facts["facts"]] == ["s-ip"]

    struct_decs = planner.execute_structured("What decisions did I make about Docker?")
    assert [d["id"] for d in struct_decs["decisions"]] == ["d-docker"]


def test_jev_rerank_chunks_uses_chunk_text_and_conv_title(tmp_path):
    db = Database(tmp_path / "jev.db")
    jev = JevSystemOneEngine(db=db)
    hits = [
        {"id": "c1", "chunk_text": "Proxmox backup schedule via PBS", "conv_title": "Homelab Backup", "rrf_score": 0.4},
        {"id": "c2", "chunk_text": "Grocery list for pasta", "conv_title": "Shopping", "rrf_score": 0.5},
        {"id": "c3", "chunk_text": "Proxmox ZFS snapshot tuning", "conv_title": "ZFS Guide", "rrf_score": 0.3},
    ]
    captured = {}

    def fake_call(state_text, schema):
        captured["state_text"] = state_text
        return {"chunk_0": 0.9, "chunk_1": 0.1, "chunk_2": 0.8}

    with (
        patch.object(jev, "get_config", return_value={"enabled": True, "api_key_configured": True}),
        patch.object(jev, "_call_jev_primitives", side_effect=fake_call),
    ):
        ranked = jev.rerank_chunks("Proxmox backup", hits, top_k=3)

    assert "Proxmox backup schedule via PBS" in captured["state_text"]
    assert "(Homelab Backup)" in captured["state_text"]
    assert ranked[0]["id"] == "c1"


# ---------------------------------------------------------------------------
# Issue #54: Immutable source_excerpt, incremental append, dedup provenance,
#            and per-conversation append_only batch conflicts
# ---------------------------------------------------------------------------


def test_source_excerpt_preserved_on_edit_and_cleared_on_delete(tmp_path):
    db = Database(tmp_path / "excerpts.db")
    long_text = "I chose SQLite WAL mode for EngramVault because " + ("a" * 600)
    conv = NormalizedConversation(
        assistant="claude_code",
        title="Arch",
        date="2026-01-01",
        external_ref="sess-1",
        messages=[NormalizedMessage(role="user", text=long_text)],
    )
    cid = db.insert_conversation_with_chunks(conv, [(0, long_text, None)])
    mid = db.get_conversation(cid)["messages"][0]["id"]

    stmt_id = db.insert_statement(
        StatementRecord(
            id="st-exc",
            entity_id=None,
            statement_type="FACT",
            subject="EngramVault",
            predicate="storage",
            object="SQLite WAL",
            author="user",
            verification_status="USER_CONFIRMED",
            source_message_id=mid,
            source_conversation_id=cid,
        )
    )
    dec_id = db.insert_decision(
        DecisionRecord(
            id="dec-exc",
            topic="Database",
            decision_text="Use SQLite WAL mode",
            author="user",
            verification_status="USER_CONFIRMED",
            source_message_id=mid,
            source_conversation_id=cid,
        )
    )

    with db.get_connection() as conn:
        st_exc = conn.execute("SELECT source_excerpt FROM statements WHERE id = ?", (stmt_id,)).fetchone()[0]
        dc_exc = conn.execute("SELECT source_excerpt FROM decisions WHERE id = ?", (dec_id,)).fetchone()[0]
        assert st_exc == long_text[:500]
        assert dc_exc == long_text[:500]

    # Edit source message -> DISPUTED, but source_excerpt stays intact!
    edited = NormalizedConversation(
        assistant="claude_code",
        title="Arch",
        date="2026-01-01",
        external_ref="sess-1",
        messages=[NormalizedMessage(role="user", text="Changed text completely")],
    )
    db.update_conversation_with_chunks(cid, edited, [(0, "Changed text completely", None)])
    with db.get_connection() as conn:
        st_row = conn.execute(
            "SELECT verification_status, source_excerpt FROM statements WHERE id = ?", (stmt_id,)
        ).fetchone()
        dc_row = conn.execute(
            "SELECT verification_status, source_excerpt FROM decisions WHERE id = ?", (dec_id,)
        ).fetchone()
        assert st_row["verification_status"] == "DISPUTED"
        assert st_row["source_excerpt"] == long_text[:500]
        assert dc_row["verification_status"] == "DISPUTED"
        assert dc_row["source_excerpt"] == long_text[:500]

    # Intentional conversation deletion clears source_excerpt for privacy
    assert db.delete_conversation(cid)
    with db.get_connection() as conn:
        assert conn.execute("SELECT source_excerpt FROM statements WHERE id = ?", (stmt_id,)).fetchone()[0] is None
        assert conn.execute("SELECT source_excerpt FROM decisions WHERE id = ?", (dec_id,)).fetchone()[0] is None


def test_incremental_append_preserves_prefix_chunks_and_dedup_keeps_msg_seq(tmp_path):
    db = Database(tmp_path / "inc.db")
    eng = EmbeddingEngine(backend="native")

    conv_v1 = NormalizedConversation(
        assistant="chatgpt",
        title="Session A",
        date="2026-01-01",
        external_ref="ext-a",
        messages=[
            NormalizedMessage(role="user", text="Message zero"),
            NormalizedMessage(role="assistant", text="Message one"),
        ],
    )
    b0 = eng.embed_to_blob("Message zero")
    b1 = eng.embed_to_blob("Message one")
    cid = db.insert_conversation_with_chunks(conv_v1, [(0, "Message zero", b0), (1, "Message one", b1)])

    with db.get_connection() as conn:
        prefix_chunks_before = [
            dict(r)
            for r in conn.execute(
                "SELECT id, chunk_index, chunk_text FROM chunks WHERE conversation_id = ? ORDER BY chunk_index ASC",
                (cid,),
            ).fetchall()
        ]
    assert len(prefix_chunks_before) == 2

    # Append message 2: prefix chunks must keep identical IDs
    conv_v2 = NormalizedConversation(
        assistant="chatgpt",
        title="Session A",
        date="2026-01-01",
        external_ref="ext-a",
        messages=conv_v1.messages + [NormalizedMessage(role="user", text="Message two appended")],
    )
    b2 = eng.embed_to_blob("Message two appended")
    res = db.update_conversation_with_chunks(cid, conv_v2, [(2, "Message two appended", b2)], append_only=True)
    assert res["incremental"] is True
    assert res["chunks_added"] == 1

    with db.get_connection() as conn:
        chunks_after = [
            dict(r)
            for r in conn.execute(
                "SELECT id, chunk_index, chunk_text FROM chunks WHERE conversation_id = ? ORDER BY chunk_index ASC",
                (cid,),
            ).fetchall()
        ]
    assert len(chunks_after) == 3
    assert chunks_after[0]["id"] == prefix_chunks_before[0]["id"]
    assert chunks_after[1]["id"] == prefix_chunks_before[1]["id"]
    assert chunks_after[2]["chunk_index"] == 2
    assert chunks_after[2]["chunk_text"] == "Message two appended"

    # Test deduplicate_by_external_ref preserves sequence_order provenance (not collapsing to message 0)
    dup_conv = NormalizedConversation(
        assistant="chatgpt",
        title="Session A short",
        date="2026-01-01",
        external_ref="ext-a",
        messages=[
            NormalizedMessage(role="user", text="Message zero"),
            NormalizedMessage(role="assistant", text="Message one"),
        ],
    )
    dup_cid = db.insert_conversation_with_chunks(dup_conv, [(0, "Message zero", b0), (1, "Message one", b1)])
    dup_msg1_id = db.get_conversation(dup_cid)["messages"][1]["id"]
    keep_msg1_id = db.get_conversation(cid)["messages"][1]["id"]

    st_id = db.insert_statement(
        StatementRecord(
            id="st-dedup",
            entity_id=None,
            statement_type="FACT",
            subject="TestObj",
            predicate="state",
            object="ok",
            author="user",
            source_message_id=dup_msg1_id,
            source_conversation_id=dup_cid,
        )
    )
    dedup_res = db.deduplicate_conversations()
    assert dedup_res["groups_merged"] == 1
    assert dedup_res["statements_reassigned"] == 1
    with db.get_connection() as conn:
        reassigned = conn.execute(
            "SELECT source_conversation_id, source_message_id FROM statements WHERE id = ?",
            (st_id,),
        ).fetchone()
        assert reassigned["source_conversation_id"] == cid
        assert reassigned["source_message_id"] == keep_msg1_id


def test_batch_ingest_append_only_reports_conflict_without_aborting_valid_sessions(tmp_path):
    db = Database(tmp_path / "batch.db")
    eng = EmbeddingEngine(backend="native")

    # Seed an existing conversation "conv-conflict"
    orig = NormalizedConversation(
        assistant="chatgpt",
        title="Existing Chat",
        date="2026-01-01",
        external_ref="conv-conflict",
        messages=[NormalizedMessage(role="user", text="Original message")],
    )
    db.insert_conversation_with_chunks(orig, [(0, "Original message", eng.embed_to_blob("Original message"))])

    # ChatGPT export JSON with 1 edited conversation + 1 brand-new valid conversation
    export_path = tmp_path / "conversations.json"
    export_path.write_text(
        json.dumps(
            [
                {
                    "id": "conv-conflict",
                    "title": "Existing Chat",
                    "create_time": 1735689600,
                    "mapping": {
                        "m1": {
                            "id": "m1",
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["Edited message that violates append_only"]},
                                "create_time": 1735689600,
                            },
                        }
                    },
                },
                {
                    "id": "conv-valid-new",
                    "title": "Valid New Chat",
                    "create_time": 1735689700,
                    "mapping": {
                        "m2": {
                            "id": "m2",
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["Brand new valid conversation"]},
                                "create_time": 1735689700,
                            },
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )

    summary = ingest_source(export_path, db, provider="chatgpt", embedder=eng, append_only=True)
    assert summary["status"] == "partial_conflict"
    assert summary["imported"] == 1
    assert summary["conflicts_count"] == 1
    assert summary["conflicts"][0]["external_ref"] == "conv-conflict"
    assert db.get_conversation_by_external_ref("chatgpt", "conv-valid-new") is not None
