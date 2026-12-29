from typing import Any, Dict, List, Optional

from engramvault.config import DEFAULT_LANG
from engramvault.db.engine import Database
from engramvault.knowledge.query_router import QueryRouter, detect_query_lang as _detect_query_lang
from engramvault.llm.client import LLMClient
from engramvault.llm.jev import JevSystemOneEngine
from engramvault.search.hybrid import HybridSearcher
from engramvault.knowledge.predicates import positive_ownership
from engramvault.knowledge.synthesis_context import (
    MAX_QUERY_LENGTH,
    assemble_context,
    has_search_terms,
    render_local_context,
    valid_citations,
)


class QueryPlanner:
    def __init__(
        self,
        db: Database,
        searcher: Optional[HybridSearcher] = None,
        llm: Optional[LLMClient] = None,
        jev: Optional[JevSystemOneEngine] = None,
        router: Optional[QueryRouter] = None,
    ):
        self.db = db
        self.searcher = searcher or HybridSearcher(db)
        self._llm = llm
        self.jev = jev or JevSystemOneEngine(db=db)
        self.router = router or QueryRouter(jev=self.jev)

    @property
    def llm(self) -> LLMClient:
        if self._llm is not None:
            return self._llm
        from engramvault.settings.manager import SettingsManager

        return SettingsManager(self.db).get_llm_client()

    def route_query(self, query: str, mode: str = "auto", lang: str = DEFAULT_LANG) -> Dict[str, Any]:
        """Routes user query via QueryRouter and executes Extractive, Structured, or Synthetic synthesis."""
        routing = self.router.classify(query, requested_mode=mode, fallback_lang=lang)
        eff_mode = routing["effective_mode"]
        eff_lang = routing["effective_lang"]
        route_decision = routing["route_decision"]

        if eff_mode == "structured":
            res = self.execute_structured(query, lang=eff_lang)
        elif eff_mode == "synthetic":
            res = self.execute_synthetic(query, lang=eff_lang, route_decision=route_decision)
        else:
            res = self.execute_extractive(query, lang=eff_lang)

        res["system_one_routing"] = route_decision
        return res

    def execute_extractive(self, query: str, limit: int = 8, lang: str = DEFAULT_LANG) -> Dict[str, Any]:
        hits = self.searcher.hybrid_search(query, limit=limit)
        return {
            "query": query,
            "mode": "extractive",
            "lang": lang,
            "count": len(hits),
            "results": hits,
            "retrieval": self.searcher.retrieval_status(),
            "answer": None,
        }

    def execute_structured(self, query: str, lang: str = DEFAULT_LANG) -> Dict[str, Any]:
        q_lower = query.lower()
        is_it = lang == "it"
        facts = []
        decisions = []
        timeline = []

        if any(w in q_lower for w in ("decision", "deciso", "scelt", "choice")):
            decisions = self.db.get_decisions()
            header = (
                "### Registro delle Decisioni Personali:" if is_it else "### Personal Decision Registry:"
            )
            summary_lines = [header]
            for d in decisions:
                summary_lines.append(
                    f"- **{d['topic']}** ({d['decided_at'][:10]}): {d['decision_text']} `[Status: {d['status']} / {d.get('verification_status', 'PENDING')}]`"
                )
            answer = "\n".join(summary_lines)

        elif any(w in q_lower for w in ("timeline", "cambiato", "setup", "evolution", "cronologia")):
            timeline = self.db.get_timeline()
            header = (
                "### Cronologia e Cambiamenti di Stato:"
                if is_it
                else "### Chronological Timeline & State Changes:"
            )
            summary_lines = [header]
            for ev in timeline:
                dt = (ev.get("event_date") or "")[:10] or "N/A"
                curr = (
                    (" (Attuale)" if ev.get("is_current") else " (Passato/Dismesso)")
                    if is_it
                    else (" (Current)" if ev.get("is_current") else " (Past/Superseded)")
                )
                summary_lines.append(
                    f"- `[{dt}]` **{ev['subject']}** -> {ev['predicate']}: *{ev['object']}*{curr} [{ev.get('verification_status', 'PENDING')}]"
                )
            answer = "\n".join(summary_lines)

        else:
            facts = [
                row
                for row in self.db.get_statements(predicate="owned_by_user", trusted_only=True)
                if positive_ownership(row["object"])
            ]
            header = (
                "### Oggetti e Componenti Attualmente Posseduti (FACT):"
                if is_it
                else "### Currently Owned Items & Verified Facts (FACT):"
            )
            summary_lines = [header]
            for f in facts:
                cat = f.get("entity_category", "general")
                src = f.get("conversation_title", "Archive")
                prov = f.get("conversation_provider", "chat")
                dt = (f.get("valid_from") or "")[:10]
                src_label = "Fonte" if is_it else "Source"
                summary_lines.append(
                    f"- **{f['subject']}** ({cat}) — *{src_label}: {prov} in '{src}' ({dt})*"
                )
            answer = "\n".join(summary_lines)

        return {
            "query": query,
            "mode": "structured",
            "lang": lang,
            "facts": facts,
            "decisions": decisions,
            "timeline": timeline,
            "answer": answer,
        }

    def execute_synthetic(
        self,
        query: str,
        lang: str = DEFAULT_LANG,
        route_decision: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Synthesize the same bounded evidence locally or through the configured provider."""
        if len(query) > MAX_QUERY_LENGTH:
            raise ValueError("Query exceeds maximum length")
        decision = route_decision or self.jev.route_query_decision(query)
        raw_hits = self.searcher.hybrid_search(query, limit=12) if has_search_terms(query) else []
        hits = self.jev.rerank_chunks(query, raw_hits, top_k=8) if raw_hits else []
        context = assemble_context(self.db, query, hits, decision.get("category", "all"))
        result = {
            "query": query,
            "lang": lang,
            "sources": context["sources"],
            "facts": context["facts"],
            "retrieval": self.searcher.retrieval_status()
            if has_search_terms(query)
            else {"mode": "bm25", "degraded": False, "reason": None},
            "evidence": context["records"],
            "context": {"token_budget": context["token_budget"], "omitted": context["omitted"]},
            "mode": "synthetic (Local Rule-based Engine)",
            "answer": render_local_context(context, lang),
        }
        active_llm = self.llm
        if active_llm.is_configured() and context["records"]:
            response = active_llm.synthesize_answer(
                query,
                context["facts"],
                context["sources"],
                lang=lang,
                evidence=context["records"],
                context_omitted=context["omitted"],
            )
            if response and valid_citations(response, context["records"]):
                result["mode"] = f"synthetic ({active_llm.provider_name.capitalize()}-powered)"
                result["answer"] = response
            else:
                result["llm_error"] = getattr(
                    getattr(active_llm, "provider_instance", None), "last_error", None
                ) or (
                    "Provider returned an invalid citation"
                    if response
                    else "Provider synthesis unavailable"
                )
                result["llm_provider"] = active_llm.provider_name
        return result
