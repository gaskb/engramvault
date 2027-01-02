"""Agent context builder repository (/context endpoint and block update drafts)."""

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Tuple

from engramvault.db.repositories.knowledge import KnowledgeRepository
from engramvault.db.repositories.memory_blocks import MemoryBlocksRepository
from engramvault.db.repositories.search import KnowledgeSearchRepository
from engramvault.verification import is_trusted_fact, is_verified

_BLOCK_TOKEN_STOPWORDS = frozenset(
    {
        "core",
        "block",
        "memory",
        "profile",
        "active",
        "general",
        "user",
        "notes",
        "info",
        "config",
        "setup",
        "system",
        "workflow",
        "standards",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_categories(categories: Optional[Any]) -> Optional[set[str]]:
    if not categories:
        return None
    if isinstance(categories, str):
        cat_list = [c.strip().lower() for c in categories.replace(";", ",").split(",") if c.strip()]
    elif isinstance(categories, (list, tuple, set)):
        cat_list = [str(c).strip().lower() for c in categories if str(c).strip()]
    else:
        cat_list = []
    return set(cat_list) if cat_list else None


def _contains_term(text_lower: str, term: str) -> bool:
    clean = term.strip().lower()
    if not clean:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", text_lower) is not None


def _infer_query_categories(clean_query: str, facts: List[Dict[str, Any]]) -> set[str]:
    """Infers relevant domain categories from matched facts and taxonomy keywords (#85)."""
    from engramvault.knowledge.taxonomy import get_category_keywords

    inferred: set[str] = set()
    for fact in facts:
        cat = (fact.get("entity_category") or "").strip().lower()
        if cat and cat != "general":
            inferred.add(cat)

    q_lower = clean_query.lower()
    for cat, keywords in get_category_keywords().items():
        cat_l = cat.strip().lower()
        if not cat_l:
            continue
        if _contains_term(q_lower, cat_l) or _contains_term(q_lower, cat_l.replace("_", " ")):
            inferred.add(cat_l)
            continue
        if any(len(part) >= 3 and _contains_term(q_lower, part) for part in cat_l.split("_")):
            inferred.add(cat_l)
            continue
        if any(_contains_term(q_lower, kw) for kw in keywords):
            inferred.add(cat_l)

    return inferred


def _block_matches_query(
    block: Dict[str, Any],
    q_lower: str,
    inferred_cats: set[str],
) -> bool:
    cat = (block.get("category") or "").strip().lower()
    if not cat:
        return True  # Global blocks are always included
    if cat in inferred_cats:
        return True
    if _contains_term(q_lower, cat) or _contains_term(q_lower, cat.replace("_", " ")):
        return True
    if any(len(part) >= 3 and _contains_term(q_lower, part) for part in cat.split("_")):
        return True

    label = (block.get("label") or "").strip().lower()
    if label and (_contains_term(q_lower, label) or _contains_term(q_lower, label.replace("_", " "))):
        return True

    meta_tokens = {
        tok
        for tok in re.findall(r"[a-z0-9]{4,}", f"{label} {block.get('title', '')}".lower().replace("_", " "))
        if tok not in _BLOCK_TOKEN_STOPWORDS
    }
    return any(_contains_term(q_lower, tok) for tok in meta_tokens)


def _filter_decisions_by_categories(
    decisions: List[Dict[str, Any]],
    clean_cats: Optional[set[str]],
) -> List[Dict[str, Any]]:
    if not clean_cats:
        return decisions
    from engramvault.knowledge.taxonomy import get_category_keywords

    kw_map = get_category_keywords()
    match_terms: set[str] = set()
    for cat in clean_cats:
        match_terms.add(cat)
        match_terms.add(cat.replace("_", " "))
        for part in cat.split("_"):
            if len(part) >= 3:
                match_terms.add(part)
        for kw in kw_map.get(cat, []):
            clean_kw = kw.strip().lower()
            if clean_kw:
                match_terms.add(clean_kw)

    matched = []
    for d in decisions:
        haystack = f"{d.get('topic', '')} {d.get('decision_text', '')}".lower()
        if any(_contains_term(haystack, term) for term in match_terms):
            matched.append(d)
    return matched


def _render_facts_markdown(facts: List[Dict[str, Any]]) -> List[str]:
    if not facts:
        return ["- _Nessun fatto verificato registrato come attivo nel Vault per questi criteri._"]

    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    for f in facts:
        by_cat.setdefault(f.get("entity_category") or "general", []).append(f)

    lines: List[str] = []
    for cat, cat_facts in sorted(by_cat.items()):
        lines.append(f"### Category: `{cat}`")
        for s in cat_facts:
            pred = s.get("predicate", "owned_by_user")
            subj = s.get("subject", "")
            obj = s.get("object", "")
            if pred in ("owned_by_user", "uses", "prefers") and obj in ("true", "1", "yes"):
                lines.append(f"- **{subj}**")
            else:
                lines.append(f"- **{subj}** [{pred}]: {obj}")
        lines.append("")
    return lines


def _render_memory_blocks_markdown(blocks: List[Dict[str, Any]]) -> List[str]:
    if not blocks:
        return []
    lines = ["", "## 🧠 Core Memory Blocks"]
    for b in blocks:
        cat_tag = f" · `{b['category']}`" if b.get("category") else " · `global`"
        lines.append(
            f"### `{b['label']}` — {b['title']} ({b['used_chars']}/{b['max_chars']} chars{cat_tag})"
        )
        content = (b.get("content") or "").strip()
        lines.append(content if content else "_(vuoto)_")
        lines.append("")
    return lines


def _render_context_markdown(
    now_iso: str,
    clean_query: str,
    clean_cats: Optional[set[str]],
    facts: List[Dict[str, Any]],
    active_decisions: List[Dict[str, Any]],
    memory_blocks: Optional[List[Dict[str, Any]]] = None,
) -> str:
    md_lines = [
        "# Profilo Utente & Contesto Homelab (EngramVault)",
        f"- **Generato il**: {now_iso[:19].replace('T', ' ')} UTC",
        f"- **Fatti Verificati Attivi**: {len(facts)}",
        f"- **Decisioni Attive**: {len(active_decisions)}",
    ]
    if memory_blocks:
        md_lines.append(f"- **Core Memory Blocks Attivi**: {len(memory_blocks)}")
    if clean_query:
        md_lines.append(f"- **Focus Semantico**: `{clean_query}`")
    if clean_cats:
        md_lines.append(f"- **Filtro Categorie**: `{', '.join(sorted(clean_cats))}`")

    if memory_blocks:
        md_lines.extend(_render_memory_blocks_markdown(memory_blocks))

    md_lines.extend(["", "## 🖥️ Fatti Verificati & Inventario Attivo"])
    md_lines.extend(_render_facts_markdown(facts))

    md_lines.append("## 📐 Decisioni Tecniche & Architetturali Attive")
    if not active_decisions:
        md_lines.append("- _Nessuna decisione attiva registrata nel Vault per questi criteri._")
    else:
        for d in active_decisions:
            st = d.get("status", "ADOPTED")
            md_lines.append(f"- **[{st}] {d.get('topic', '')}**: {d.get('decision_text', '')}")

    return "\n".join(md_lines).strip()


def _format_draft_fact_line(fact: Dict[str, Any]) -> str:
    subj = (fact.get("subject") or "").strip()
    pred = (fact.get("predicate") or "owned_by_user").strip()
    obj = (fact.get("object") or "").strip()
    if pred in ("owned_by_user", "uses", "prefers") and obj.lower() in ("true", "1", "yes"):
        return f"- **{subj}**"
    return f"- **{subj}** ({pred}): {obj}"


def _format_draft_decision_line(dec: Dict[str, Any]) -> str:
    status = (dec.get("status") or "ADOPTED").strip().upper()
    topic = (dec.get("topic") or "").strip()
    text = (dec.get("decision_text") or "").strip()
    return f"- [{status}] **{topic}**: {text}"


def _fact_already_in_block(fact: Dict[str, Any], existing_lower: str) -> bool:
    subj = (fact.get("subject") or "").strip().lower()
    obj = (fact.get("object") or "").strip().lower()
    if not subj or subj not in existing_lower:
        return False
    if obj in ("true", "1", "yes", ""):
        return True
    return obj in existing_lower


def _decision_already_in_block(dec: Dict[str, Any], existing_lower: str) -> bool:
    topic = (dec.get("topic") or "").strip().lower()
    text = (dec.get("decision_text") or "").strip().lower()
    if not topic or topic not in existing_lower:
        return False
    snippet = text[:40].strip()
    return not snippet or snippet in existing_lower


def _fit_lines_to_budget(existing_content: str, max_chars: int, lines: List[str]) -> Tuple[List[str], int]:
    """Selects as many candidate lines as fit cleanly within `max_chars` when appended."""
    fitting: List[str] = []
    current_len = len(existing_content)
    for line in lines:
        sep = 1 if current_len > 0 else 0
        if current_len + sep + len(line) <= max_chars:
            fitting.append(line)
            current_len += sep + len(line)
    return fitting, len(lines) - len(fitting)


class ContextRepository:
    """Builds compacted user/homelab context summaries for LLM prompt injection."""

    def __init__(
        self,
        knowledge: KnowledgeRepository,
        search: KnowledgeSearchRepository,
        memory_blocks: Optional[MemoryBlocksRepository] = None,
    ):
        self._knowledge = knowledge
        self._search = search
        self._memory_blocks = memory_blocks

    def _collect_active_decisions(
        self,
        clean_cats: Optional[set[str]],
        max_decisions: int,
    ) -> List[Dict[str, Any]]:
        active = self._knowledge.get_decisions(limit=max_decisions * 2, active_verified_only=True)
        return _filter_decisions_by_categories(active, clean_cats)[:max_decisions]

    def _collect_query_context(
        self,
        clean_query: str,
        clean_cats: Optional[set[str]],
        max_facts: int,
        max_decisions: int,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        k_res = self._search.search(query=clean_query, limit=max_facts * 2)
        raw_facts = [
            s for s in k_res.get("statements", [])
            if is_trusted_fact(s)
        ]
        if clean_cats:
            raw_facts = [f for f in raw_facts if (f.get("entity_category") or "general").lower() in clean_cats]
        facts = raw_facts[:max_facts]

        raw_decisions = [
            d for d in k_res.get("decisions", [])
            if is_verified(d) and d.get("status") in ("ADOPTED", "EVALUATING")
        ]
        active_decisions = _filter_decisions_by_categories(raw_decisions, clean_cats)[:max_decisions]
        return facts, active_decisions

    def _select_active_blocks(
        self,
        clean_query: str,
        clean_cats: Optional[set[str]],
        clean_blocks: Optional[set[str]],
        facts: List[Dict[str, Any]],
        include_all_blocks: bool,
    ) -> List[Dict[str, Any]]:
        if self._memory_blocks is None:
            return []
        if clean_blocks:
            return self._memory_blocks.list_blocks(include_inactive=False, labels=sorted(clean_blocks))
        if clean_cats:
            return self._memory_blocks.list_blocks(include_inactive=False, categories=sorted(clean_cats))
        all_active = self._memory_blocks.list_blocks(include_inactive=False)
        if not clean_query or include_all_blocks:
            return all_active
        inferred_cats = _infer_query_categories(clean_query, facts)
        q_lower = clean_query.lower()
        return [b for b in all_active if _block_matches_query(b, q_lower, inferred_cats)]

    def build_agent_context(
        self,
        query: Optional[str] = None,
        categories: Optional[Any] = None,
        max_facts: int = 50,
        max_decisions: int = 20,
        blocks: Optional[Any] = None,
        include_all_blocks: bool = False,
    ) -> Dict[str, Any]:
        """Builds a high-speed (<50ms), compacted user and homelab context summary."""
        now_iso = _utc_now_iso()
        clean_cats = _normalize_categories(categories)
        clean_blocks = _normalize_categories(blocks)
        clean_query = (query or "").strip()

        if clean_query:
            facts, active_decisions = self._collect_query_context(
                clean_query, clean_cats, max_facts, max_decisions
            )
        else:
            facts = self._knowledge.get_statements(
                trusted_only=True,
                categories=list(clean_cats) if clean_cats else None,
                limit=max_facts,
            )
            active_decisions = self._collect_active_decisions(clean_cats, max_decisions)

        active_blocks = self._select_active_blocks(
            clean_query=clean_query,
            clean_cats=clean_cats,
            clean_blocks=clean_blocks,
            facts=facts,
            include_all_blocks=include_all_blocks,
        )

        return {
            "generated_at": now_iso,
            "query": clean_query or None,
            "categories": sorted(clean_cats) if clean_cats else None,
            "blocks_count": len(active_blocks),
            "memory_blocks": active_blocks,
            "facts_count": len(facts),
            "decisions_count": len(active_decisions),
            "facts": facts,
            "decisions": active_decisions,
            "context_markdown": _render_context_markdown(
                now_iso, clean_query, clean_cats, facts, active_decisions, active_blocks
            ),
        }

    def draft_block_updates(
        self,
        label: str,
        limit: int = 20,
        since: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Drafts lightweight, zero-LLM update suggestions for a Core Memory Block (#85)."""
        if self._memory_blocks is None:
            raise LookupError("Core Memory Blocks repository unavailable")
        block = self._memory_blocks.get_block(label)
        if not block:
            raise LookupError(f"Memory block '{label}' not found")

        cutoff = (since or "").strip() or (block.get("updated_at") or "")
        block_cat = (block.get("category") or "").strip().lower() or None
        existing_content = block.get("content") or ""
        existing_lower = existing_content.lower()
        max_items = max(1, min(int(limit), 100))

        raw_facts = self._knowledge.get_statements(
            trusted_only=True,
            categories=[block_cat] if block_cat else None,
            limit=None,
        )
        new_facts = [
            f
            for f in raw_facts
            if (not cutoff or max(f.get("verified_at") or "", f.get("valid_from") or "") > cutoff)
            and not _fact_already_in_block(f, existing_lower)
        ]
        new_facts.sort(
            key=lambda f: max(f.get("verified_at") or "", f.get("valid_from") or ""),
            reverse=True,
        )

        raw_decisions = self._knowledge.get_decisions(limit=None, active_verified_only=True)
        if block_cat:
            raw_decisions = _filter_decisions_by_categories(raw_decisions, {block_cat})
        new_decisions = [
            d
            for d in raw_decisions
            if (not cutoff or max(d.get("verified_at") or "", d.get("decided_at") or "") > cutoff)
            and not _decision_already_in_block(d, existing_lower)
        ]
        new_decisions.sort(
            key=lambda d: max(d.get("verified_at") or "", d.get("decided_at") or ""),
            reverse=True,
        )

        candidate_lines: List[str] = []
        included_facts = 0
        included_decisions = 0
        for fact in new_facts:
            if len(candidate_lines) >= max_items:
                break
            line = _format_draft_fact_line(fact)
            if line not in candidate_lines:
                candidate_lines.append(line)
                included_facts += 1
        for dec in new_decisions:
            if len(candidate_lines) >= max_items:
                break
            line = _format_draft_decision_line(dec)
            if line not in candidate_lines:
                candidate_lines.append(line)
                included_decisions += 1

        fitting_lines, overflow_count = _fit_lines_to_budget(
            existing_content, int(block["max_chars"]), candidate_lines
        )
        suggested_append = "\n".join(fitting_lines)
        suggested_content = (
            f"{existing_content}\n{suggested_append}"
            if (existing_content and suggested_append)
            else (suggested_append or existing_content)
        )

        return {
            "label": block["label"],
            "title": block["title"],
            "category": block_cat,
            "since": cutoff or None,
            "used_chars": block["used_chars"],
            "max_chars": block["max_chars"],
            "remaining_chars": block["remaining_chars"],
            "new_facts_count": included_facts,
            "new_decisions_count": included_decisions,
            "candidate_lines": candidate_lines,
            "suggested_append": suggested_append,
            "suggested_content": suggested_content,
            "overflow_count": overflow_count,
            "fits_budget": overflow_count == 0,
        }
