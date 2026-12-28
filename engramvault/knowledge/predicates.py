"""Cardinality and value semantics for the configurable knowledge taxonomy."""

import re

TRUE_VALUES = {"true", "1", "yes", "si", "sì", "attivo", "active", "enabled", "presente", "posseduto"}
FALSE_VALUES = {
    "false",
    "0",
    "no",
    "disattivato",
    "spento",
    "venduto",
    "dismesso",
    "disabled",
    "assente",
}
DEFAULT_POLICIES = {
    **dict.fromkeys(
        (
            "primary_db",
            "main_db",
            "database",
            "default_database",
            "version",
            "os",
            "operating_system",
            "architecture",
            "ip_address",
            "port",
            "primary_interface",
            "status",
            "model",
            "framework",
            "default_theme",
            "host",
        ),
        "singleton",
    ),
    **dict.fromkeys(
        ("uses", "depends_on", "connected_to", "runs_on", "installed_on", "prefers", "configured_with"),
        "multiple",
    ),
    "owned_by_user": "boolean",
}
ALIASES = {
    "main_db": "primary_db",
    "default_database": "primary_db",
    "database": "primary_db",
    "operating_system": "os",
    "owns": "owned_by_user",
}


def normalize_predicate(value: str) -> str:
    key = re.sub(r"[\s-]+", "_", value.strip().casefold())
    return ALIASES.get(key, key)


def predicate_policy(value: str) -> str:
    from engramvault.knowledge.taxonomy import get_active_taxonomy

    return (
        get_active_taxonomy()
        .get("predicate_policies", DEFAULT_POLICIES)
        .get(normalize_predicate(value), "unknown")
    )


def normalized_value(value: str, predicate: str) -> str:
    clean = value.strip().casefold()
    if predicate_policy(predicate) == "boolean":
        if clean in TRUE_VALUES:
            return "true"
        if clean in FALSE_VALUES:
            return "false"
    return " ".join(clean.split())


def positive_ownership(value: str) -> bool:
    return normalized_value(value, "owned_by_user") == "true"
