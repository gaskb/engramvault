"""Zero-latency local heuristic fallbacks and primitive utilities for Jev System 1."""

from typing import Any, Dict

VALID_CATEGORIES = [
    "all",
    "audiocassette",
    "audio_interface",
    "hardware_deck",
    "audio_pro_studio",
    "ham_radio",
    "homelab_infra",
    "hardware_pc",
    "software",
    "project",
    "cooking",
    "personal_life",
    "general",
]

_CATEGORY_ALIASES = {
    "audio": "audio_interface",
    "hardware": "hardware_pc",
    "homelab": "homelab_infra",
    "infra": "homelab_infra",
    "cassette": "audiocassette",
}

_EXTRACTIVE_KEYWORDS = (
    "dove ho parlato",
    "quando ho detto",
    "citami",
    "trova la chat",
    "cerca",
    "where did i mention",
    "when did i say",
    "find the chat",
)

_STRUCTURED_KEYWORDS = (
    "cosa possiedo",
    "quali ho",
    "elenco delle",
    "quali cassette possiedo",
    "che setup",
    "decisioni prese",
    "cosa ho deciso",
    "what do i own",
    "list my",
    "what equipment",
    "what decisions",
)

_ENRICH_SIGNAL_WORDS = (
    "possiedo",
    "comprato",
    "ho preso",
    "uso ",
    "deciso",
    "scelto",
    "server",
    "scheda",
    "cassetta",
    "docker",
    "proxmox",
    "i own",
    "bought",
    "decided",
    "configured",
)


def safe_float(val: Any, default: float = 0.0) -> float:
    """Safely converts arbitrary values (str, bool, num) to float without raising exceptions."""
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    val_s = str(val).strip().lower()
    if val_s in ("true", "yes", "1"):
        return 1.0
    if val_s in ("false", "no", "0"):
        return 0.0
    try:
        return float(val_s)
    except (ValueError, TypeError):
        return default


def normalize_jev_category(raw_category: Any) -> str:
    cat = str(raw_category or "all").lower().strip()
    cat = _CATEGORY_ALIASES.get(cat, cat)
    return cat if cat in VALID_CATEGORIES else "all"


def heuristic_route_query_decision(query: str) -> Dict[str, Any]:
    """Zero-latency local heuristic fallback for query routing and category classification."""
    q_lower = (query or "").lower()
    if any(k in q_lower for k in _EXTRACTIVE_KEYWORDS):
        mode = "extractive"
    elif any(k in q_lower for k in _STRUCTURED_KEYWORDS):
        mode = "structured"
    else:
        mode = "synthetic"

    from engramvault.knowledge.extractor import guess_category

    detected_cat = guess_category(query)
    if detected_cat == "general":
        detected_cat = "all"

    strict_owned = 0.9 if any(w in q_lower for w in ("che ho", "possiedo", "mio", "miei", "i own", "my ")) else 0.3
    is_dec = 0.9 if any(w in q_lower for w in ("deciso", "decision", "scelto", "perché abbiamo", "why did we")) else 0.1

    return {
        "mode": mode,
        "category": detected_cat,
        "strict_owned_only": strict_owned,
        "is_decision_lookup": is_dec,
        "engine": "local_heuristic",
    }


def heuristic_enrichment_gate(conversation_snippet: str) -> Dict[str, Any]:
    """Local heuristic fallback for enrichment gatekeeping."""
    text_low = (conversation_snippet or "").lower()
    has_signal = any(w in text_low for w in _ENRICH_SIGNAL_WORDS) or len(text_low) > 250
    return {
        "should_enrich": bool(has_signal),
        "has_permanent_fact": 0.75 if has_signal else 0.2,
        "has_architectural_decision": 0.65 if has_signal else 0.1,
        "confidence": 0.75 if has_signal else 0.2,
        "engine": "local_heuristic",
    }
