import json
import logging
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional
from engramvault.db.engine import Database, utc_now_iso
from engramvault.db.models import DecisionRecord, StatementRecord
from engramvault.knowledge.contradiction import detect_contradiction
from engramvault.knowledge.dedup import find_duplicate_decision, find_duplicate_statement
from engramvault.knowledge.extractor import KnowledgeExtractor, guess_category
from engramvault.llm.client import LLMClient, parse_llm_json
from engramvault.llm.jev import JevSystemOneEngine

logger = logging.getLogger("engramvault.enricher")

_GENERIC_CLAIM_SUBJECTS = frozenset({
    "ai", "llm", "python", "javascript", "typescript", "java", "go", "rust", "bash", "shell",
    "docker", "linux", "windows", "macos", "ubuntu", "debian", "git", "github", "gitlab",
    "sql", "sqlite", "postgres", "postgresql", "mysql", "redis", "database", "db",
    "http", "https", "api", "rest", "json", "yaml", "html", "css", "web", "cloud",
    "server", "network", "rete", "security", "sicurezza", "backup", "storage", "ram", "cpu", "gpu",
    "software", "hardware", "code", "codice", "audio", "video", "music", "musica",
    "general", "user", "utente", "system", "sistema", "project", "progetto", "homelab",
})

_BANAL_CLAIM_PREFIXES = (
    "è un linguaggio", "is a programming language", "è un sistema operativo", "is an operating system",
    "è un database", "is a database", "è uno strumento", "is a tool", "usa container", "uses containers",
    "fai backup", "make backups", "è importante", "is important",
)


def is_valid_claim_candidate(subject: str, object_value: str) -> bool:
    """Deterministic entity-grounding guard rejecting generic or encyclopedic AI claims (#62)."""
    clean_subj = (subject or "").strip()
    clean_obj = (object_value or "").strip()
    if len(clean_subj) < 3 or len(clean_obj) < 12:
        return False
    low_subj = clean_subj.casefold()
    if low_subj in _GENERIC_CLAIM_SUBJECTS:
        return False
    # Reject single generic lowercase words without digits/punctuation (e.g. "containers", "routing")
    if " " not in clean_subj and not any(ch.isdigit() or ch in "-._/" for ch in clean_subj):
        if clean_subj.islower():
            return False
    low_obj = clean_obj.casefold()
    if any(low_obj.startswith(pref) for pref in _BANAL_CLAIM_PREFIXES):
        return False
    return True


class FatalLLMError(RuntimeError):
    """Raised when the configured LLM returns a fatal billing or auth error (401/402/403)."""


def _is_fatal_llm_error(err: Optional[str]) -> bool:
    if not err:
        return False
    low = err.lower()
    return any(
        marker in low
        for marker in ("http 401", "http 402", "http 403", "insufficient balance", "unauthorized", "invalid api key")
    )


def _clean_str(val: Any, default: str = "") -> str:
    """Sanitizes text by removing null bytes and unpaired Unicode surrogates."""
    if val is None:
        return default
    s = str(val).replace("\x00", "")
    # Remove surrogate code points that crash utf-8 encoders in SQLite
    return s.encode("utf-8", "ignore").decode("utf-8").strip()


def _compact_code_blocks(text: str, max_block_chars: int = 280) -> str:
    """Compacts lengthy fenced code blocks so log dumps don't exhaust the LLM context budget."""
    if "```" not in text:
        return text

    def _repl(match: re.Match) -> str:
        block = match.group(0)
        if len(block) <= max_block_chars:
            return block
        head = block[:140].rstrip()
        tail = block[-100:].lstrip()
        return f"{head}\n... [codice/log compattato] ...\n{tail}"

    return re.sub(r"```[\s\S]*?```", _repl, text)


def build_enrichment_dialogue_window(
    messages: List[Dict[str, Any]], max_chars: int = 6000
) -> str:
    """
    Constructs a context window for LLM knowledge extraction (Issue #15).
    When the dialogue exceeds `max_chars`, preserves:
    - Head (~40%): initial problem statement and setup context
    - High-signal middle user turns (up to ~10%): explicit decisions/ownership mentions
    - Tail (~50%): final resolution, conclusions, and adopted architectural decisions
    """
    if not messages:
        return ""

    formatted_lines: List[str] = []
    for m in messages:
        role = (m.get("role") or "user").upper()
        raw_content = (m.get("content") or "").strip()
        compacted = _compact_code_blocks(raw_content)
        formatted_lines.append(f"{role}: {compacted}")

    full_text = "\n\n".join(formatted_lines)
    if len(full_text) <= max_chars:
        return full_text

    head_budget = int(max_chars * 0.38)
    tail_budget = int(max_chars * 0.52)
    mid_budget = max_chars - head_budget - tail_budget - 80

    head_part = full_text[:head_budget].rsplit("\n", 1)[0] or full_text[:head_budget]
    tail_part = full_text[-tail_budget:]
    if "\n" in tail_part:
        tail_part = tail_part.split("\n", 1)[1]

    # Collect high-signal user lines in the middle that aren't already in head or tail
    signal_kws = ("deciso", "scelto", "adottat", "comprat", "vendut", "possiedo", "decided", "chosen", "bought")
    mid_signals: List[str] = []
    used_mid = 0
    for line in formatted_lines[1:-1]:
        if not line.startswith("USER:"):
            continue
        low = line.lower()
        if any(kw in low for kw in signal_kws) and line not in head_part and line not in tail_part:
            snippet = line[:300]
            if used_mid + len(snippet) <= mid_budget:
                mid_signals.append(snippet)
                used_mid += len(snippet) + 2

    if mid_signals:
        mid_block = "\n".join(mid_signals)
        return f"{head_part}\n\n[... turni centrali rilevanti ...]\n{mid_block}\n\n[... conclusione conversazione ...]\n{tail_part}"
    return f"{head_part}\n\n[... parte centrale omessa per budget token ...]\n\n{tail_part}"


def resolve_source_message_id(
    messages: List[Dict[str, Any]],
    *search_terms: str,
    role_hint: Optional[str] = None,
) -> Optional[str]:
    """
    Finds the specific message ID in `messages` where a fact, claim, or decision was stated (Issue #15).
    Falls back to the first message ID if no message has lexical overlap.
    """
    if not messages:
        return None
    fallback_id = messages[0].get("id")

    combined = " ".join(t for t in search_terms if t).lower()
    tokens = [t for t in re.findall(r"\b[\w\-\.\+]{3,}\b", combined) if t not in ("true", "false", "owned_by_user", "decisione", "personale")]
    if not tokens:
        return fallback_id

    best_id = fallback_id
    best_score = 0.0
    primary_phrase = (search_terms[0] or "").strip().lower() if search_terms else ""

    for msg in messages:
        content_low = (msg.get("content") or "").lower()
        if not content_low:
            continue
        score = 0.0
        if primary_phrase and len(primary_phrase) >= 3 and primary_phrase in content_low:
            score += 4.0
        matched_tokens = sum(1 for tok in tokens if tok in content_low)
        score += matched_tokens * 1.5
        if score > 0 and role_hint and (msg.get("role") or "").lower() == role_hint.lower():
            score += 1.0

        # Prefer later messages on tie (e.g. final conclusions)
        if score > best_score or (score > 0 and score == best_score):
            best_score = score
            best_id = msg.get("id") or fallback_id

    return best_id


class KnowledgeEnricher:
    """
    Batch processor to systematically extract and structure knowledge (entities, facts,
    claims, decisions, timeline) across conversations using external/local LLM or heuristic rules,
    with optional Jev System 1 Gatekeeper pre-filtering.
    """

    def __init__(
        self,
        db: Database,
        llm: Optional[LLMClient] = None,
        delay_between_calls: float = 0.1,
        jev: Optional[JevSystemOneEngine] = None,
    ):
        self.db = db
        self._custom_llm = llm
        self.delay_between_calls = delay_between_calls
        self.extractor = KnowledgeExtractor(db, trusted_source=False)
        self.jev = jev or JevSystemOneEngine(db=db)
        self.is_running = False
        self._thread: Optional[threading.Thread] = None

        m_name = self.llm.model if self.llm.is_configured() else "rule-based-heuristics"
        self.status: Dict[str, Any] = {
            "is_running": False,
            "total_to_process": 0,
            "processed": 0,
            "failed": 0,
            "new_facts": 0,
            "new_decisions": 0,
            "new_relations": 0,
            "jev_filtered": 0,
            "current_conversation": "",
            "extractor_model": m_name,
            "error": None,
        }

    @property
    def llm(self) -> LLMClient:
        if self._custom_llm is not None:
            return self._custom_llm
        from engramvault.settings.manager import SettingsManager
        return SettingsManager(self.db).get_llm_client()

    def get_status(self) -> Dict[str, Any]:
        st = dict(self.status)
        st["jev_gatekeeper"] = self.jev.get_public_status()
        try:
            total_convs = self.db.get_stats().get("conversations", 0)
            unenriched = self.db.count_unenriched_conversations()
            st["total_conversations"] = total_convs
            st["unenriched_count"] = unenriched
            st["enriched_count"] = max(0, total_convs - unenriched)
        except Exception as exc:
            logger.debug("Failed to calculate enrich stats: %s", exc)
            st["total_conversations"] = 0
            st["unenriched_count"] = 0
            st["enriched_count"] = 0
        return st

    def extract_with_llm(
        self, conv_record: Dict[str, Any], start_msg_index: int = 0
    ) -> Optional[Dict[str, Any]]:
        """Invokes configured LLM with prompt for structured entity/fact/claim/decision extraction."""
        all_messages = conv_record.get("messages", [])
        if not all_messages:
            return None
        if 0 < start_msg_index < len(all_messages):
            # Include up to 2 preceding turns for conversational context around newly appended turns (#80)
            messages = all_messages[max(0, start_msg_index - 2) :]
        else:
            messages = all_messages

        # Build Head + Tail dialogue window up to 6000 chars for token budget (Issue #15)
        dialogue_text = build_enrichment_dialogue_window(messages, max_chars=6000)

        # Optional System 1 Jev Gatekeeper pre-filter before calling expensive System 2 LLM
        if self.jev.get_config().get("enabled"):
            gate = self.jev.evaluate_enrichment_gate(f"TITLE: {conv_record.get('title', '')}\n{dialogue_text[:2500]}")
            if not gate.get("should_enrich", True):
                self.status["jev_filtered"] = self.status.get("jev_filtered", 0) + 1
                return {"entities": [], "facts": [], "claims": [], "decisions": [], "jev_filtered": True}

        known_cats = self.db.get_entity_categories()
        fallback_cats = [
            "homelab_infra", "hardware_pc", "software", "project", "personal_life", "general"
        ]
        merged_cats = list(dict.fromkeys(known_cats + fallback_cats))
        cats_hint = ", ".join(merged_cats[:25])

        system_prompt = (
            "Sei un estrattore di conoscenza per la memoria personale di uno sviluppatore.\n"
            "Analizza il dialogo ed estrai SOLO informazioni certe e concrete in JSON con questo schema:\n"
            "{\n"
            "  \"entities\": [{\"name\": \"...\", \"category\": \"<categoria>\"}],\n"
            "  \"facts\": [{\"subject\": \"...\", \"predicate\": \"owned_by_user|uses|configured_with|preference|...\", \"object\": \"...\", \"notes\": \"...\"}],\n"
            "  \"claims\": [{\"subject\": \"...\", \"predicate\": \"suitable_for|hardware_quality|compatibility|quirk|limit\", \"object\": \"...\"}],\n"
            "  \"decisions\": [{\"topic\": \"...\", \"decision\": \"...\", \"status\": \"ADOPTED|EVALUATING|ABANDONED\"}],\n"
            "  \"relations\": [{\"from_entity\": \"...\", \"relation\": \"connected_to|runs_on|part_of|depends_on|compatible_with|subproject_of|uses|created_by\", \"to_entity\": \"...\"}]\n"
            "}\n"
            "Regole di categorizzazione entità (Open-World Dynamic Taxonomy):\n"
            f"- Categorie esistenti consigliate: {cats_hint}.\n"
            "- Se un'entità appartiene chiaramente a una di queste categorie, riusala.\n"
            "- Se appartiene a un nuovo dominio specialistico (es. 'fotografia', 'audio_pro_studio', 'domotica'), crea una nuova categoria sintetica in snake_case (tutto minuscolo, senza spazi).\n"
            "- Usa 'general' solo come ultima risorsa per concetti generici o astratti.\n"
            "Regole tassative sui contenuti:\n"
            "1. 'facts': SOLO ciò che l'utente dichiara esplicitamente di possedere, usare, configurare o fare.\n"
            "2. 'claims': SOLO informazioni tecniche specialistiche, comparative o operative NON ovvie legate a un modello, dispositivo o strumento concreto (es. limiti hardware, quirk di configurazione, compatibilità specifica, comportamento comparativo). IGNORA definizioni enciclopediche, spiegazioni introduttive o consigli generici (es. 'Docker usa container', 'Python è un linguaggio interpretato', 'fai backup regolari'). Se non ci sono claim specialistici concreti, restituisci `\"claims\": []`.\n"
            "3. 'relations': SOLO relazioni logiche o fisiche dirette tra due entità concrete (es. dispositivo -> host, app -> container/db).\n"
            "4. Rispondi ESCLUSIVAMENTE con il blocco JSON valido, senza testo introduttivo."
        )

        user_content = f"TITOLO: {conv_record.get('title', '')}\nDATA: {conv_record.get('created_at', '')[:10]}\n\nDIALOGO:\n{dialogue_text}"

        self._last_llm_error: Optional[str] = None
        active_llm = self.llm
        res = active_llm.chat_completion(
            messages=[{"role": "user", "content": user_content}],
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=1500,
        )
        if res is None:
            self._last_llm_error = getattr(getattr(active_llm, "provider_instance", None), "last_error", None)
        return parse_llm_json(res)

    def _ingest_llm_entities(self, parsed: Dict[str, Any]) -> Dict[str, str]:
        extracted_entity_cats: Dict[str, str] = {}
        for ent in parsed.get("entities", []):
            name = _clean_str(ent.get("name") if isinstance(ent, dict) else "")
            raw_cat = _clean_str(ent.get("category") if isinstance(ent, dict) else "")
            cat = raw_cat or guess_category(name, db=self.db)
            if name:
                self.db.upsert_entity(name, cat)
                extracted_entity_cats[name.strip().lower()] = cat
        return extracted_entity_cats

    def _ingest_llm_facts(
        self,
        parsed: Dict[str, Any],
        entity_cats: Dict[str, str],
        conv_record: Dict[str, Any],
        conv_id: str,
        model_name: str,
    ) -> int:
        count = 0
        ts = conv_record.get("created_at")
        messages = conv_record.get("messages") or []
        first_msg_id = messages[0]["id"] if messages else None

        for f in parsed.get("facts", []):
            if not isinstance(f, dict):
                continue
            subj = _clean_str(f.get("subject"))
            if not subj:
                continue
            pred = _clean_str(f.get("predicate"), "owned_by_user")
            obj = _clean_str(f.get("object"), "true")
            dup = find_duplicate_statement(self.db, subj, pred, str(obj), statement_type="FACT")
            if dup.get("is_duplicate"):
                continue
            cat = entity_cats.get(subj.strip().lower()) or guess_category(subj, db=self.db)
            ent_id = self.db.upsert_entity(subj, cat)

            conflict = detect_contradiction(
                self.db, subj, pred, str(obj), statement_type="FACT", entity_category=cat
            )
            conflict_json = json.dumps(conflict, ensure_ascii=False) if conflict.get("has_conflict") else None
            # AI-extracted assertions require confirmation before changing trusted state.

            src_msg_id = resolve_source_message_id(
                messages, subj, str(obj), _clean_str(f.get("notes")), role_hint="user"
            ) or first_msg_id
            stmt = StatementRecord(
                id=str(uuid.uuid4()),
                entity_id=ent_id,
                statement_type="FACT",
                subject=subj,
                predicate=pred,
                object=str(obj),
                author="assistant",
                verification_status="DISPUTED" if conflict_json else "PENDING",
                confidence=1.0,
                source_message_id=src_msg_id,
                source_conversation_id=conv_id,
                valid_from=ts,
                is_current=1,
                supersedes_id=None,
                notes=_clean_str(f.get("notes")) or f"Estratto da {model_name}",
                conflict_json=conflict_json,
            )
            self.db.insert_statement(stmt, deduplicate=True)
            self.status["new_facts"] += 1
            count += 1
        return count

    def _ingest_llm_claims(
        self,
        parsed: Dict[str, Any],
        entity_cats: Dict[str, str],
        conv_record: Dict[str, Any],
        conv_id: str,
        model_name: str,
    ) -> int:
        count = 0
        ts = conv_record.get("created_at")
        messages = conv_record.get("messages") or []
        first_msg_id = messages[0]["id"] if messages else None

        for c in parsed.get("claims", []):
            if not isinstance(c, dict):
                continue
            subj = _clean_str(c.get("subject"))
            obj = _clean_str(c.get("object"))
            if not subj or not obj or not is_valid_claim_candidate(subj, obj):
                continue
            pred = _clean_str(c.get("predicate"), "technical_claim")
            cat = entity_cats.get(subj.strip().lower()) or guess_category(subj, db=self.db)
            ent_id = self.db.upsert_entity(subj, cat)

            conflict = detect_contradiction(
                self.db, subj, pred, str(obj), statement_type="CLAIM", entity_category=cat
            )
            conflict_json = json.dumps(conflict, ensure_ascii=False) if conflict.get("has_conflict") else None
            src_msg_id = resolve_source_message_id(
                messages, subj, str(obj), role_hint="assistant"
            ) or first_msg_id

            stmt = StatementRecord(
                id=str(uuid.uuid4()),
                entity_id=ent_id,
                statement_type="CLAIM",
                subject=subj,
                predicate=pred,
                object=str(obj),
                author="assistant",
                confidence=0.85,
                source_message_id=src_msg_id,
                source_conversation_id=conv_id,
                valid_from=ts,
                is_current=1,
                notes=f"Claim tecnico estratto da {model_name}",
                conflict_json=conflict_json,
            )
            self.db.insert_statement(stmt, deduplicate=True)
            count += 1
        return count

    def _ingest_llm_decisions(
        self,
        parsed: Dict[str, Any],
        conv_record: Dict[str, Any],
        conv_id: str,
    ) -> int:
        count = 0
        ts = conv_record.get("created_at")
        messages = conv_record.get("messages") or []
        first_msg_id = messages[0]["id"] if messages else None

        for d in parsed.get("decisions", []):
            if not isinstance(d, dict):
                continue
            dec_text = _clean_str(d.get("decision"))
            if not dec_text:
                continue
            topic = _clean_str(d.get("topic"), "Decisione Personale")
            status_val = _clean_str(d.get("status"), "ADOPTED").upper()
            if status_val not in ("EVALUATING", "ADOPTED", "ABANDONED", "SUPERSEDED"):
                status_val = "ADOPTED"

            dup = find_duplicate_decision(self.db, topic, dec_text, status=status_val)
            if dup.get("is_duplicate"):
                continue

            src_msg_id = resolve_source_message_id(
                messages, dec_text, topic, role_hint="user"
            ) or first_msg_id
            dec = DecisionRecord(
                id=str(uuid.uuid4()),
                topic=topic,
                decision_text=dec_text,
                status=status_val,
                author="assistant",
                decided_at=ts or "N/D",
                source_message_id=src_msg_id,
                source_conversation_id=conv_id,
            )
            self.db.insert_decision(dec)
            self.status["new_decisions"] += 1
            count += 1
        return count

    def _ingest_llm_relations(
        self,
        parsed: Dict[str, Any],
        entity_cats: Dict[str, str],
        conv_record: Dict[str, Any],
    ) -> int:
        from engramvault.db.models import RelationRecord

        count = 0
        messages = conv_record.get("messages") or []
        first_msg_id = messages[0]["id"] if messages else None

        for r in parsed.get("relations", []):
            if not isinstance(r, dict):
                continue
            f_ent = _clean_str(r.get("from_entity"))
            t_ent = _clean_str(r.get("to_entity"))
            if not f_ent or not t_ent or f_ent.lower() == t_ent.lower():
                continue
            rel_type = _clean_str(r.get("relation") or r.get("relation_type"), "relates_to")
            f_cat = entity_cats.get(f_ent.lower()) or guess_category(f_ent, db=self.db)
            t_cat = entity_cats.get(t_ent.lower()) or guess_category(t_ent, db=self.db)
            f_id = self.db.upsert_entity(f_ent, f_cat)
            t_id = self.db.upsert_entity(t_ent, t_cat)
            src_msg_id = resolve_source_message_id(messages, f_ent, t_ent) or first_msg_id
            rel_rec = RelationRecord(
                id=str(uuid.uuid4()),
                from_entity_id=f_id,
                to_entity_id=t_id,
                relation_type=rel_type,
                source_message_id=src_msg_id,
            )
            self.db.insert_relation(rel_rec, verification_status="PENDING", author="assistant")
            self.status["new_relations"] = self.status.get("new_relations", 0) + 1
            count += 1
        return count

    def _ingest_heuristic_fallback(
        self, conv_record: Dict[str, Any], conv_id: str, start_msg_index: int = 0
    ) -> int:
        from engramvault.adapters.base import NormalizedConversation, NormalizedMessage

        norm_msgs = [
            NormalizedMessage(role=m["role"], text=m["content"], ts=m["ts"])
            for m in conv_record["messages"]
        ]
        norm_conv = NormalizedConversation(
            assistant=conv_record["provider"],
            title=conv_record["title"],
            date=conv_record["created_at"],
            external_ref=conv_record["external_ref"],
            messages=norm_msgs,
        )
        self.extractor.extract_from_conversation(
            norm_conv, conv_id, conv_record["messages"], start_msg_index=start_msg_index
        )
        return 1

    def _enrich_single_conversation(self, conv_id: str, title: str, model_name: str) -> None:
        conv_record = self.db.get_conversation(conv_id)
        if not conv_record or not conv_record.get("messages"):
            self.db.mark_conversation_enriched(conv_id, model_name, 0)
            self.status["processed"] += 1
            return

        start_msg_index = 0
        raw_meta = conv_record.get("metadata_json")
        if raw_meta:
            try:
                parsed_meta = json.loads(raw_meta)
                if isinstance(parsed_meta, dict):
                    prev_cnt = int(parsed_meta.get("enriched_message_count") or 0)
                    if 0 < prev_cnt < len(conv_record["messages"]):
                        start_msg_index = prev_cnt
            except (ValueError, TypeError):
                start_msg_index = 0

        parsed = None
        self._last_llm_error = None
        if self.llm.is_configured():
            try:
                parsed = self.extract_with_llm(conv_record, start_msg_index=start_msg_index)
            except Exception as parse_exc:
                logger.warning(
                    "Errore durante estrazione LLM per conversazione '%s' (%s): %s",
                    title, conv_id, parse_exc,
                )
                parsed = None
            if parsed is None and _is_fatal_llm_error(self._last_llm_error):
                raise FatalLLMError(
                    f"Batch interrotto per errore LLM ({model_name}): {self._last_llm_error}"
                )

        if parsed and isinstance(parsed, dict):
            entity_cats = self._ingest_llm_entities(parsed)
            extracted_count = (
                self._ingest_llm_facts(parsed, entity_cats, conv_record, conv_id, model_name)
                + self._ingest_llm_claims(parsed, entity_cats, conv_record, conv_id, model_name)
                + self._ingest_llm_decisions(parsed, conv_record, conv_id)
                + self._ingest_llm_relations(parsed, entity_cats, conv_record)
            )
        elif not self.llm.is_configured():
            extracted_count = self._ingest_heuristic_fallback(
                conv_record, conv_id, start_msg_index=start_msg_index
            )
        elif self._last_llm_error:
            # Transient LLM error (429/5xx/timeout/connection): leave unenriched for retry (#72)
            self.status["failed"] = self.status.get("failed", 0) + 1
            self.status["error"] = self._last_llm_error
            logger.warning(
                "Skipping enrichment mark for '%s' (%s) after transient LLM error: %s",
                title,
                conv_id,
                self._last_llm_error,
            )
            return
        else:
            extracted_count = 0

        self.db.mark_conversation_enriched(conv_id, model_name, extracted_count)
        self.status["processed"] += 1

    def run_batch(
        self,
        limit: Optional[int] = None,
        rebuild: bool = False,
        delay: Optional[float] = None,
        wipe_all: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes batch enrichment across conversations.
        Supports resume or rebuild (preserving USER_CONFIRMED/manual records unless `wipe_all=True`).
        """
        if delay is not None:
            self.delay_between_calls = delay

        if rebuild:
            logger.info(
                "Modalità --rebuild (wipe_all=%s): azzeramento knowledge layer estratto...",
                wipe_all,
            )
            self.db.reset_knowledge_layer(wipe_all=wipe_all)

        unenriched = self.db.get_unenriched_conversations(limit=limit)
        total = len(unenriched)

        self.is_running = True
        model_name = self.llm.model if self.llm.is_configured() else "heuristics-engine"
        self.status = {
            "is_running": True,
            "total_to_process": total,
            "processed": 0,
            "failed": 0,
            "new_facts": 0,
            "new_decisions": 0,
            "new_relations": 0,
            "current_conversation": "",
            "extractor_model": model_name,
            "error": None,
        }

        logger.info(f"Avvio batch enrichment su {total} conversazioni con modello '{model_name}'...")

        try:
            for item in unenriched:
                if not self.is_running:
                    logger.info("Batch enrichment interrotto manualmente.")
                    break

                conv_id = item["id"]
                title = item.get("title", "")
                self.status["current_conversation"] = title

                try:
                    self._enrich_single_conversation(conv_id, title, model_name)
                except FatalLLMError as fatal_exc:
                    logger.error("%s", fatal_exc)
                    self.status["error"] = str(fatal_exc)
                    self.is_running = False
                    break
                except Exception as conv_exc:
                    logger.error(
                        "Errore durante l'elaborazione della conversazione '%s' (%s): %s",
                        title, conv_id, conv_exc, exc_info=True,
                    )
                    try:
                        self.db.mark_conversation_enriched(conv_id, model_name, 0)
                        self.status["processed"] += 1
                    except Exception:
                        pass

                if self.delay_between_calls > 0:
                    time.sleep(self.delay_between_calls)

        except Exception as e:
            logger.error(f"Errore durante batch enrich: {e}", exc_info=True)
            self.status["error"] = str(e)
        finally:
            self.is_running = False
            self.status["is_running"] = False

        return self.get_status()

    def start_background(
        self,
        limit: Optional[int] = None,
        rebuild: bool = False,
        delay: Optional[float] = None,
        wipe_all: bool = False,
    ):
        """Launches batch enrich in a background daemon thread."""
        if self.is_running:
            return
        self._thread = threading.Thread(
            target=self.run_batch,
            kwargs={"limit": limit, "rebuild": rebuild, "delay": delay, "wipe_all": wipe_all},
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self.is_running = False
