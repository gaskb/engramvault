"""Verification is independent of record type and extraction confidence."""

from typing import Any, Mapping

TRUSTED_STATES = ("USER_CONFIRMED", "SOURCE_VERIFIED", "AUTHORIZED_AGENT")
VERIFICATION_STATES = (*TRUSTED_STATES, "PENDING", "DISPUTED", "REJECTED")


def is_verified(record: Mapping[str, Any]) -> bool:
    return record.get("verification_status") in TRUSTED_STATES


def is_trusted_fact(record: Mapping[str, Any]) -> bool:
    return (
        record.get("statement_type") == "FACT" and record.get("is_current") == 1 and is_verified(record)
    )


def trusted_fact_sql(alias: str = "s") -> str:
    return (
        f"{alias}.statement_type = 'FACT' AND {alias}.is_current = 1 "
        f"AND {alias}.verification_status IN ('USER_CONFIRMED', 'SOURCE_VERIFIED', 'AUTHORIZED_AGENT')"
    )


def statement_label(record: Mapping[str, Any]) -> str:
    kind = record.get("statement_type", "CLAIM")
    if is_verified(record):
        if record.get("is_current") != 1:
            return f"{kind} / HISTORICAL"
        return (
            f"{kind} / AUTHORIZED_AGENT"
            if record.get("verification_status") == "AUTHORIZED_AGENT"
            else kind
        )
    return f"{kind} / {record.get('verification_status', 'PENDING')}"
