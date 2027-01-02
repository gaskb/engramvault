"""Relevance-filtered, bounded evidence shared by both synthesis paths."""

import json
import logging
import re
from itertools import zip_longest

from engramvault.config import _env
from engramvault.knowledge.predicates import normalize_predicate, positive_ownership
from engramvault.verification import is_trusted_fact

logger = logging.getLogger(__name__)
DEFAULT_BUDGET = 8192
BYTES_PER_TOKEN = 4
MAX_RECORDS = 24
MAX_QUERY_LENGTH = 4000


def context_budget() -> int:
    try:
        return max(1024, min(32768, int(_env("SYNTHESIS_CONTEXT_TOKENS", str(DEFAULT_BUDGET)))))
    except ValueError:
        logger.warning("Invalid synthesis context budget; using default")
        return DEFAULT_BUDGET


def serialize_evidence(records: list[dict]) -> str:
    return json.dumps(records, ensure_ascii=False, separators=(",", ":"))


def evidence_record(kind: str, row: dict, text: str, state: str, conversation_id=None) -> dict:
    return {
        "citation": f"{kind}:{row['id']}",
        "kind": kind,
        "id": row["id"],
        "state": state,
        "text": text[:900],
        "truncated": len(text) > 900,
        "conversation_id": conversation_id or row.get("source_conversation_id"),
        "message_id": row.get("source_message_id") or row.get("message_id"),
        "date": (row.get("valid_from") or row.get("decided_at") or row.get("created_at") or "")[:10],
    }


def statement_evidence(row: dict) -> dict:
    state = row.get("verification_status", "PENDING")
    if row.get("is_current") != 1:
        state = f"HISTORICAL / {state}"
    elif row.get("conflict_json") or state == "DISPUTED":
        state = f"CONFLICT / {state}"
    return evidence_record(
        "statement",
        row,
        f"{row['statement_type']} {row['subject']} — {row['predicate']}: {row['object']}",
        state,
    )


def _unique(rows: list[dict]) -> list[dict]:
    return list({row["id"]: row for row in rows}.values())


def _inventory_matches(query: str, rows: list[dict], hits: list[dict], category: str) -> list[dict]:
    query_lower = query.casefold()
    terms = set(re.findall(r"\b[\w.-]{3,}\b", query_lower))
    excerpts = " ".join((hit.get("chunk_text") or "").casefold() for hit in hits[:4])
    generic = bool(re.search(r"\b(own|possiedo|possied[oi]|inventario|inventory)\b", query_lower))
    matched = []
    for row in rows:
        subject = row["subject"].casefold()
        cat = (row.get("entity_category") or "").casefold()
        if (
            (cat and (cat == category or cat in query_lower))
            or any(t in subject for t in terms)
            or subject in excerpts
        ):
            matched.append(row)
    # A generic inventory request is meaningful even without a specific entity.
    return matched or (rows[:8] if generic else [])


def has_search_terms(query: str) -> bool:
    return any(sum(char.isalnum() for char in token) >= 2 for token in re.findall(r"\b[\w.-]{2,}\b", query))


def assemble_context(db, query: str, hits: list[dict], category: str = "all") -> dict:
    budget = context_budget()
    if not has_search_terms(query):
        return {"records": [], "facts": [], "sources": [], "omitted": 0, "token_budget": budget}
    knowledge = (
        db.search_knowledge(query, limit=MAX_RECORDS + 1, include_historical=True)
        if query.strip()
        else {"statements": [], "decisions": []}
    )
    statements = knowledge["statements"]
    # Preserve category-aware inventory selection and avoid unrelated inventory in the provider prompt.
    inventory = [
        row
        for row in db.get_statements(predicate="owned_by_user", trusted_only=True)
        if positive_ownership(row["object"])
    ]
    statements = _unique(_inventory_matches(query, inventory, hits, category) + statements)
    entity_ids = list(dict.fromkeys(row["entity_id"] for row in statements if row.get("entity_id")))[:12]
    # Relationship-only questions can match names even when the entities have no statements.
    # Avoid scanning the entire entities table in Python (#75): match in SQL via INSTR().
    query_lower = query.casefold()
    if len(entity_ids) < 12:
        with db.get_connection() as conn:
            matched_ents = conn.execute(
                """
                SELECT id FROM entities
                WHERE LENGTH(TRIM(normalized_name)) >= 2
                  AND INSTR(?, normalized_name) > 0
                LIMIT 24
                """,
                (query_lower,),
            ).fetchall()
        for row in matched_ents:
            if row["id"] not in entity_ids:
                entity_ids.append(row["id"])
                if len(entity_ids) >= 12:
                    break
    # Match competing values even when manual/agent records have no entity ID.
    subjects = list(dict.fromkeys(row["subject"] for row in statements))[:12]
    for subject in subjects:
        predicates = {
            normalize_predicate(row["predicate"]) for row in statements if row["subject"] == subject
        }
        related = db.get_statements(subject=subject, limit=MAX_RECORDS + 1)
        statements.extend(
            row
            for row in related
            if normalize_predicate(row["predicate"]) in predicates
            and row.get("verification_status") != "REJECTED"
        )
    for entity_id in entity_ids:
        if not any(row.get("entity_id") == entity_id for row in statements):
            related = db.get_statements(entity_id=entity_id, limit=MAX_RECORDS + 1)
            statements.extend(row for row in related if row.get("verification_status") != "REJECTED")
    statements = _unique(statements)
    decisions = knowledge["decisions"]
    relations = db.find_related_entities(entity_ids, limit=12)
    # Keep disputed and pending records distinct and select across evidence types.
    verified = [row for row in statements if is_trusted_fact(row) and not row.get("conflict_json")]
    uncertain = [
        row for row in statements if row not in verified and row.get("verification_status") != "REJECTED"
    ]
    # Active Core Memory Blocks (#37, #75): always include global blocks + category/entity-matching blocks.
    memory_blocks: list[dict] = []
    if hasattr(db, "list_memory_blocks"):
        cat_clean = (category or "all").strip().lower()
        matched_stmt_cats = {
            (row.get("entity_category") or "").strip().lower()
            for row in statements
            if row.get("entity_category")
        }
        for blk in db.list_memory_blocks(include_inactive=False):
            content = (blk.get("content") or "").strip()
            if not content:
                continue
            blk_cat = (blk.get("category") or "").strip().lower()
            if (
                cat_clean in ("all", "general", "")
                or not blk_cat
                or blk_cat == cat_clean
                or blk_cat in matched_stmt_cats
            ):
                memory_blocks.append(blk)

    groups = [
        [
            (
                evidence_record(
                    "memory_block",
                    blk,
                    f"[{blk['label']}] {blk['title']}: {(blk.get('content') or '').strip()}",
                    "CORE MEMORY / ACTIVE",
                ),
                blk,
            )
            for blk in memory_blocks[:MAX_RECORDS]
        ],
        [(statement_evidence(row), row) for row in verified[:MAX_RECORDS]],
        [
            (
                evidence_record(
                    "decision",
                    row,
                    f"{row['topic']}: {row['decision_text']}",
                    f"{row['status']} / {row.get('verification_status', 'PENDING')}",
                ),
                row,
            )
            for row in decisions[:MAX_RECORDS]
        ],
        [
            (
                evidence_record(
                    "relation",
                    row,
                    f"{row['from_name']} — {row['relation_type']} → {row['to_name']}",
                    "GRAPH / SOURCE RECORDED"
                    if row.get("source_message_id")
                    else "GRAPH / SOURCE MISSING",
                    row.get("source_conversation_id"),
                ),
                row,
            )
            for row in relations
        ],
        [(statement_evidence(row), row) for row in uncertain[:MAX_RECORDS]],
        [
            (
                evidence_record(
                    "chunk",
                    row,
                    row["chunk_text"],
                    "ARCHIVED EXCERPT / UNVERIFIED",
                    row.get("conversation_id"),
                ),
                row,
            )
            for row in hits
            if row.get("id")
        ],
    ]
    records: list[dict] = []
    facts: list[dict] = []
    sources: list[dict] = []
    omitted = (
        max(0, len(verified) - MAX_RECORDS)
        + max(0, len(uncertain) - MAX_RECORDS)
        + max(0, len(decisions) - MAX_RECORDS)
    )
    budget_bytes = budget * BYTES_PER_TOKEN
    for group in zip_longest(*groups):
        for item in group:
            if item is None:
                continue
            record, row = item
            # Approximate token budget (~4 UTF-8 bytes/token) without a tokenizer dependency (#75).
            if len(serialize_evidence(records + [record]).encode("utf-8")) > budget_bytes:
                omitted += 1
                continue
            records.append(record)
            if record["kind"] == "statement" and is_trusted_fact(row) and not row.get("conflict_json"):
                if row.get("predicate") != "owned_by_user" or positive_ownership(row["object"]):
                    facts.append(row)
            if record["kind"] == "chunk":
                sources.append(row)
    logger.info("Synthesis evidence selected=%d omitted=%d budget=%d", len(records), omitted, budget)
    return {
        "records": records,
        "facts": facts,
        "sources": sources,
        "omitted": omitted,
        "token_budget": budget,
    }


def _plain_markdown(value: str) -> str:
    """Encode archived punctuation so it cannot produce Markdown links or HTML."""
    return re.sub(r"[&<>\[\]()*_`!#|~\\]", lambda match: f"&#{ord(match[0])};", " ".join(value.split()))


def valid_citations(answer: str, records: list[dict]) -> bool:
    conversations = {row["conversation_id"] for row in records if row["conversation_id"]}
    citations = {row["citation"] for row in records}
    linked = re.findall(r"(?:#conv-|conversation://)([A-Za-z0-9_-]+)", answer)
    referenced = re.findall(r"`((?:memory_block|statement|decision|relation|chunk):[^`]+)`", answer)
    return all(cid in conversations for cid in linked) and all(ref in citations for ref in referenced)


def render_local_context(context: dict, lang: str) -> str:
    is_it = lang == "it"
    if not context["records"]:
        return (
            "Nessuna evidenza pertinente nel Vault." if is_it else "No relevant evidence in the Vault."
        )
    headings = {
        "memory_block": ("Core Memory Blocks", "Core Memory Blocks"),
        "statement": ("Conoscenze e verifica", "Knowledge and verification"),
        "decision": ("Decisioni e stato", "Decisions and status"),
        "relation": ("Relazioni del grafo", "Graph relationships"),
        "chunk": ("Estratti delle conversazioni", "Conversation excerpts"),
    }
    lines = [
        "Sintesi locale delle evidenze archiviate." if is_it else "Local synthesis of archived evidence."
    ]
    for kind, labels in headings.items():
        rows = [record for record in context["records"] if record["kind"] == kind]
        if not rows:
            continue
        lines.append(f"\n#### {labels[0 if is_it else 1]}")
        for record in rows:
            citation = f"`{_plain_markdown(record['citation'])}`"
            if re.fullmatch(r"[A-Za-z0-9_-]+", record["conversation_id"] or ""):
                citation += f" [Source](#conv-{record['conversation_id']})"
            lines.append(
                f"- [{_plain_markdown(record['state'])}] {_plain_markdown(record['text'])} ({_plain_markdown(record['date'] or '—')}) {citation}"
            )
    # Correlate selected verified inventory with selected technical evidence locally.
    owned = [row for row in context["facts"] if row.get("predicate") == "owned_by_user"]
    comparisons = []
    for item in owned[:6]:
        subject = item["subject"]
        related = [
            record
            for record in context["records"]
            if record["kind"] == "chunk" and subject.casefold() in record["text"].casefold()
        ]
        if related:
            excerpt = related[0]
            comparisons.append(
                f"- **{_plain_markdown(subject)}** — {_plain_markdown(excerpt['text'][:320])} `{_plain_markdown(excerpt['citation'])}`"
            )
    if comparisons:
        lines.append(
            "\n#### "
            + ("Confronto con l'inventario verificato" if is_it else "Verified inventory comparison")
        )
        lines.extend(comparisons)
    if context["omitted"]:
        lines.append(
            "\nAlcune evidenze omesse per il budget configurato."
            if is_it
            else "\nSome evidence omitted due to the configured budget."
        )
    return "\n".join(lines)
