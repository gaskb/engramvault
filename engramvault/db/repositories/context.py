"""Agent context builder repository (/context endpoint)."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from engramvault.db.repositories.knowledge import KnowledgeRepository
from engramvault.db.repositories.memory_blocks import MemoryBlocksRepository
from engramvault.db.repositories.search import KnowledgeSearchRepository
from engramvault.verification import is_trusted_fact, is_verified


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
        if any(term in haystack for term in match_terms):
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

    def build_agent_context(
        self,
        query: Optional[str] = None,
        categories: Optional[Any] = None,
        max_facts: int = 50,
        max_decisions: int = 20,
        blocks: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Builds a high-speed (<50ms), compacted user and homelab context summary."""
        now_iso = _utc_now_iso()
        clean_cats = _normalize_categories(categories)
        clean_blocks = _normalize_categories(blocks)
        clean_query = (query or "").strip()

        active_blocks: List[Dict[str, Any]] = []
        if self._memory_blocks is not None:
            active_blocks = self._memory_blocks.list_blocks(
                include_inactive=False,
                categories=sorted(clean_cats) if clean_cats else None,
                labels=sorted(clean_blocks) if clean_blocks else None,
            )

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
