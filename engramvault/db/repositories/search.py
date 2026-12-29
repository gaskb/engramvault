"""Structured Knowledge Layer search repository (FTS5 + LIKE fallback)."""

import logging
import re
import sqlite3
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("engramvault.db.search")

_STOPWORDS = {
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "a", "da", "in",
    "con", "su", "per", "tra", "fra", "che", "chi", "cui", "non", "più", "quale",
    "quali", "quanto", "quanti", "dove", "quando", "come", "perché", "ho", "hai",
    "ha", "abbiamo", "sono", "è", "era", "stato", "del", "della", "dei", "delle",
    "nel", "nella", "nei", "nelle", "sul", "sulla", "sui", "sulle", "al", "alla",
    "the", "and", "for", "with", "about", "what", "how", "why", "from",
}


class KnowledgeSearchRepository:
    """Searches statements, decisions, and conversation titles using FTS5 with LIKE fallback."""

    def __init__(self, get_connection: Callable[[], sqlite3.Connection]):
        self._get_connection = get_connection

    def search(
        self,
        query: str,
        limit: int = 15,
        category: Optional[str] = None,
        provider: Optional[str] = None,
        include_historical: bool = False,
    ) -> Dict[str, Any]:
        raw_tokens = re.findall(r"\b[\w\-\.]{2,}\b", (query or "").lower())
        tokens = [t for t in raw_tokens if t not in _STOPWORDS]
        if not tokens and raw_tokens:
            tokens = raw_tokens

        safe_fts_terms = [re.sub(r"[^a-zA-Z0-9_]", "", t) for t in tokens[:8]]
        safe_fts_terms = [t for t in safe_fts_terms if len(t) >= 2]
        fts_expr = " OR ".join(f'"{t}"*' for t in safe_fts_terms)

        with self._get_connection() as conn:
            statements: List[Dict[str, Any]] = []
            decisions: List[Dict[str, Any]] = []

            if fts_expr:
                statements = self._search_statements_fts(conn, fts_expr, limit, category, provider, include_historical)
                decisions = self._search_decisions_fts(conn, fts_expr, limit, provider)

            if not statements:
                statements = self._search_statements_like(conn, tokens, limit, category, provider, include_historical)

            if not decisions:
                decisions = self._search_decisions_like(conn, tokens, limit, provider)

            c_sql = "SELECT id, provider, external_ref, title, created_at FROM conversations WHERE 1=1"
            c_params: List[Any] = []
            if provider:
                c_sql += " AND LOWER(provider) = LOWER(?)"
                c_params.append(provider)
            if tokens:
                c_clauses = []
                for t in tokens[:8]:
                    c_clauses.append("LOWER(title) LIKE ?")
                    c_params.append(f"%{t}%")
                c_sql += " AND (" + " OR ".join(c_clauses) + ")"
            c_sql += " ORDER BY created_at DESC LIMIT ?"
            c_params.append(min(limit, 10))
            conversations = [dict(r) for r in conn.execute(c_sql, c_params).fetchall()]

            return {
                "tokens": tokens,
                "statements": statements,
                "decisions": decisions,
                "conversations": conversations,
            }

    def _search_statements_fts(
        self,
        conn: sqlite3.Connection,
        fts_expr: str,
        limit: int,
        category: Optional[str],
        provider: Optional[str],
        include_historical: bool = False,
    ) -> List[Dict[str, Any]]:
        try:
            sql = """
                SELECT s.*, e.name AS entity_name, e.category AS entity_category,
                       c.title AS conversation_title, c.provider AS conversation_provider
                FROM statements_fts f
                JOIN statements s ON s.id = f.id
                LEFT JOIN entities e ON s.entity_id = e.id
                LEFT JOIN conversations c ON s.source_conversation_id = c.id
                WHERE statements_fts MATCH ? AND s.verification_status <> 'REJECTED'
            """
            params: List[Any] = [fts_expr]
            if not include_historical:
                sql += " AND s.is_current = 1"
            if category:
                sql += " AND LOWER(e.category) = LOWER(?)"
                params.append(category)
            if provider:
                sql += " AND LOWER(c.provider) = LOWER(?)"
                params.append(provider)
            sql += " ORDER BY CASE WHEN s.statement_type = 'FACT' AND s.verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT') THEN 0 ELSE 1 END, bm25(statements_fts) ASC LIMIT ?"
            params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        except Exception as exc:
            logger.debug("statements_fts query fallback: %s", exc)
            return []

    def _search_decisions_fts(
        self,
        conn: sqlite3.Connection,
        fts_expr: str,
        limit: int,
        provider: Optional[str],
    ) -> List[Dict[str, Any]]:
        try:
            sql = """
                SELECT d.*, c.title AS conversation_title, c.provider AS conversation_provider
                FROM decisions_fts f
                JOIN decisions d ON d.id = f.id
                LEFT JOIN conversations c ON d.source_conversation_id = c.id
                WHERE decisions_fts MATCH ? AND d.verification_status <> 'REJECTED'
            """
            params: List[Any] = [fts_expr]
            if provider:
                sql += " AND LOWER(c.provider) = LOWER(?)"
                params.append(provider)
            sql += " ORDER BY bm25(decisions_fts) ASC, d.decided_at DESC LIMIT ?"
            params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        except Exception as exc:
            logger.debug("decisions_fts query fallback: %s", exc)
            return []

    def _search_statements_like(
        self,
        conn: sqlite3.Connection,
        tokens: List[str],
        limit: int,
        category: Optional[str],
        provider: Optional[str],
        include_historical: bool = False,
    ) -> List[Dict[str, Any]]:
        sql = """
            SELECT s.*, e.name AS entity_name, e.category AS entity_category,
                   c.title AS conversation_title, c.provider AS conversation_provider
            FROM statements s
            LEFT JOIN entities e ON s.entity_id = e.id
            LEFT JOIN conversations c ON s.source_conversation_id = c.id
            WHERE s.verification_status <> 'REJECTED'
        """
        params: List[Any] = []
        if not include_historical:
            sql += " AND s.is_current = 1"
        if category:
            sql += " AND LOWER(e.category) = LOWER(?)"
            params.append(category)
        if provider:
            sql += " AND LOWER(c.provider) = LOWER(?)"
            params.append(provider)
        if tokens:
            clauses = []
            for t in tokens[:8]:
                like_val = f"%{t}%"
                clauses.append(
                    "(LOWER(s.subject) LIKE ? OR LOWER(s.predicate) LIKE ? OR LOWER(s.object) LIKE ? "
                    "OR LOWER(COALESCE(s.notes, '')) LIKE ? OR LOWER(COALESCE(e.category, '')) LIKE ?)"
                )
                params.extend([like_val, like_val, like_val, like_val, like_val])
            sql += " AND (" + " OR ".join(clauses) + ")"
        sql += " ORDER BY CASE WHEN s.statement_type = 'FACT' AND s.verification_status IN ('USER_CONFIRMED','SOURCE_VERIFIED','AUTHORIZED_AGENT') THEN 0 ELSE 1 END, s.confidence DESC, s.valid_from DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def _search_decisions_like(
        self,
        conn: sqlite3.Connection,
        tokens: List[str],
        limit: int,
        provider: Optional[str],
    ) -> List[Dict[str, Any]]:
        sql = """
            SELECT d.*, c.title AS conversation_title, c.provider AS conversation_provider
            FROM decisions d
            LEFT JOIN conversations c ON d.source_conversation_id = c.id
            WHERE d.verification_status <> 'REJECTED'
        """
        params: List[Any] = []
        if provider:
            sql += " AND LOWER(c.provider) = LOWER(?)"
            params.append(provider)
        if tokens:
            clauses = []
            for t in tokens[:8]:
                like_val = f"%{t}%"
                clauses.append(
                    "(LOWER(d.topic) LIKE ? OR LOWER(d.decision_text) LIKE ? OR LOWER(COALESCE(c.title, '')) LIKE ?)"
                )
                params.extend([like_val, like_val, like_val])
            sql += " AND (" + " OR ".join(clauses) + ")"
        sql += " ORDER BY d.decided_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
