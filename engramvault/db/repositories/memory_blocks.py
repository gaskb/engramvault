"""Core Memory Blocks repository with explicit character budget enforcement (#37)."""

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_UNSET = object()


class BlockBudgetExceededError(ValueError):
    """Raised when a memory block's content exceeds its max_chars budget."""

    def __init__(self, used_chars: int, max_chars: int, label: str = ""):
        self.used_chars = used_chars
        self.max_chars = max_chars
        self.label = label
        super().__init__(
            f"Memory block '{label}' exceeds character budget: {used_chars} / {max_chars} chars"
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_block_label(raw: str) -> str:
    clean = re.sub(r"[\s]+", "_", (raw or "").strip().lower())
    if not _LABEL_RE.match(clean):
        raise ValueError(
            "Invalid block label: use 1-64 lowercase alphanumeric characters, '_' or '-' starting with a letter/digit"
        )
    return clean


def _enrich_block(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    content = d.get("content") or ""
    max_chars = int(d.get("max_chars") or 2000)
    used = len(content)
    d["used_chars"] = used
    d["remaining_chars"] = max(0, max_chars - used)
    d["is_active"] = bool(d.get("is_active", 1))
    return d


class MemoryBlocksRepository:
    """CRUD and context-filtered retrieval for persistent Core Memory Blocks."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def list_blocks(
        self,
        include_inactive: bool = False,
        categories: Optional[Sequence[str]] = None,
        labels: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        where = ["1=1"]
        params: List[Any] = []
        if not include_inactive:
            where.append("is_active = 1")
        if labels:
            clean_labels = [lbl.strip().lower() for lbl in labels if str(lbl).strip()]
            if clean_labels:
                ph = ",".join("?" for _ in clean_labels)
                where.append(f"LOWER(label) IN ({ph})")
                params.extend(clean_labels)
            else:
                return []
        elif categories:
            clean_cats = [c.strip().lower() for c in categories if str(c).strip()]
            if clean_cats:
                ph = ",".join("?" for _ in clean_cats)
                where.append(f"(category IS NULL OR TRIM(category) = '' OR LOWER(category) IN ({ph}))")
                params.extend(clean_cats)

        sql = f"SELECT * FROM memory_blocks WHERE {' AND '.join(where)} ORDER BY label ASC"
        with self._get_connection() as conn:
            return [_enrich_block(r) for r in conn.execute(sql, params).fetchall()]

    def get_block(self, label: str) -> Optional[Dict[str, Any]]:
        clean = (label or "").strip().lower()
        if not clean:
            return None
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM memory_blocks WHERE LOWER(label) = ? LIMIT 1", (clean,)
            ).fetchone()
            return _enrich_block(row) if row else None

    def create_block(
        self,
        label: str,
        title: str,
        content: str = "",
        max_chars: int = 2000,
        category: Optional[str] = None,
        is_active: bool = True,
    ) -> Dict[str, Any]:
        norm_label = normalize_block_label(label)
        clean_title = (title or "").strip() or norm_label
        clean_content = content or ""
        eff_max = int(max_chars)
        if eff_max < 100 or eff_max > 50000:
            raise ValueError("max_chars must be between 100 and 50000")
        if len(clean_content) > eff_max:
            raise BlockBudgetExceededError(len(clean_content), eff_max, norm_label)
        clean_cat = (category or "").strip().lower() or None
        now_iso = _utc_now_iso()
        bid = str(uuid.uuid4())
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM memory_blocks WHERE LOWER(label) = ?", (norm_label,)
            ).fetchone()
            if exists:
                raise FileExistsError(f"Memory block '{norm_label}' already exists")
            conn.execute(
                """
                INSERT INTO memory_blocks (id, label, title, content, max_chars, category, is_active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bid, norm_label, clean_title, clean_content, eff_max, clean_cat, 1 if is_active else 0, now_iso),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM memory_blocks WHERE id = ?", (bid,)).fetchone()
            return _enrich_block(row)

    def update_block(
        self,
        label: str,
        content: Optional[str] = None,
        title: Optional[str] = None,
        max_chars: Optional[int] = None,
        category: Any = _UNSET,
        is_active: Optional[bool] = None,
        operation: str = "replace",
        reviewer: str = "user",
    ) -> Dict[str, Any]:
        clean = (label or "").strip().lower()
        if operation not in ("replace", "append"):
            raise ValueError("operation must be 'replace' or 'append'")
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM memory_blocks WHERE LOWER(label) = ? LIMIT 1", (clean,)
            ).fetchone()
            if not existing:
                raise LookupError(f"Memory block '{label}' not found")
            eff_max = int(max_chars) if max_chars is not None else int(existing["max_chars"])
            if eff_max < 100 or eff_max > 50000:
                raise ValueError("max_chars must be between 100 and 50000")

            if content is not None:
                if operation == "append":
                    prev = existing["content"] or ""
                    new_content = f"{prev}\n{content}" if prev else content
                else:
                    new_content = content
            else:
                new_content = existing["content"] or ""

            if len(new_content) > eff_max:
                raise BlockBudgetExceededError(len(new_content), eff_max, existing["label"])

            new_title = (title or "").strip() if title is not None else existing["title"]
            if not new_title:
                new_title = existing["label"]
            new_cat = (
                existing["category"]
                if category is _UNSET
                else ((category or "").strip().lower() or None)
            )
            new_active = (1 if is_active else 0) if is_active is not None else int(existing["is_active"])
            now_iso = _utc_now_iso()

            conn.execute(
                """
                UPDATE memory_blocks
                SET title = ?, content = ?, max_chars = ?, category = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_content, eff_max, new_cat, new_active, now_iso, existing["id"]),
            )
            prev_status = "ACTIVE" if int(existing["is_active"]) else "INACTIVE"
            resulting_status = "ACTIVE" if new_active else "INACTIVE"
            conn.execute(
                """
                INSERT INTO verification_events (
                    record_kind, record_id, action, reviewer, reviewed_at, previous_status, resulting_status
                ) VALUES ('memory_block', ?, ?, ?, ?, ?, ?)
                """,
                (existing["id"], f"update_block:{operation}", reviewer, now_iso, prev_status, resulting_status),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM memory_blocks WHERE id = ?", (existing["id"],)).fetchone()
            return _enrich_block(row)

    def delete_block(self, label: str) -> bool:
        clean = (label or "").strip().lower()
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM memory_blocks WHERE LOWER(label) = ?", (clean,))
            conn.commit()
            return cur.rowcount > 0
