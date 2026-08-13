"""Persistent FTS5 index over document chunks.

This layer is intentionally separate from extraction:
`KnowledgeCenterService` still uses its per-document in-memory inverted
index, while this table powers cross-document keyword search and source
location lookup.

Chinese text is pre-tokenized with the same term generator used by the
in-memory retriever, so two-character medical terms remain searchable even
though FTS5's built-in tokenizers do not segment CJK well.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

from app.db.database import Database
from app.services.evidence_retrieval_service_v2 import _terms

logger = logging.getLogger("zoe-cdss")


class FtsSearchService:
    """SQLite FTS5 search/backfill helpers for `chunks_fts`."""

    def __init__(self, db: Database):
        self.db = db
        self._available = True

    def ensure_index(self) -> None:
        if not self._available:
            return
        try:
            with self.db.connect() as conn:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        chunk_id UNINDEXED,
                        doc_id UNINDEXED,
                        doc_title UNINDEXED,
                        section_title UNINDEXED,
                        page_no UNINDEXED,
                        chunk_index UNINDEXED,
                        search_terms,
                        content UNINDEXED,
                        tokenize='unicode61'
                    )
                    """
                )
                count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
                if count == 0:
                    self._backfill(conn)
        except sqlite3.OperationalError as exc:
            # Python builds without FTS5 must not break parsing/extraction.
            if "fts5" in str(exc).lower() or "no such module" in str(exc).lower():
                self._available = False
                logger.warning("FTS5 unavailable, cross-document search disabled: %s", exc)
                return
            raise

    def index_document(self, doc_id: str) -> None:
        self.ensure_index()
        if not self._available:
            return
        with self.db.connect() as conn:
            conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
            rows = conn.execute(
                "SELECT id, doc_id, doc_title, content, page_no, section_title, chunk_index "
                "FROM chunks WHERE doc_id = ? ORDER BY chunk_index",
                (doc_id,),
            ).fetchall()
            for row in rows:
                searchable = " ".join(
                    part for part in (row["doc_title"], row["section_title"], row["content"]) if part
                )
                conn.execute(
                    "INSERT INTO chunks_fts"
                    "(chunk_id, doc_id, doc_title, section_title, page_no, chunk_index, search_terms, content) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row["id"],
                        row["doc_id"],
                        row["doc_title"] or "",
                        row["section_title"] or "",
                        row["page_no"] or 0,
                        row["chunk_index"],
                        self._terms_text(searchable),
                        row["content"] or "",
                    ),
                )

    def remove_document(self, doc_id: str) -> None:
        self.ensure_index()
        if not self._available:
            return
        with self.db.connect() as conn:
            conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))

    def search(
        self,
        query: str,
        limit: int = 20,
        offset: int = 0,
        doc_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        query = (query or "").strip()
        if not query:
            return [], 0
        self.ensure_index()
        if not self._available:
            return [], 0

        match = self._match_query(query)
        if not match:
            return [], 0

        where = "chunks_fts MATCH ?"
        args: list[Any] = [match]
        if doc_id:
            where += " AND doc_id = ?"
            args.append(doc_id)

        with self.db.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM chunks_fts WHERE {where}", args
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT chunk_id, doc_id, doc_title, section_title, page_no, chunk_index, "
                f"content, bm25(chunks_fts) AS score "
                f"FROM chunks_fts WHERE {where} ORDER BY score LIMIT ? OFFSET ?",
                (*args, max(1, int(limit)), max(0, int(offset))),
            ).fetchall()

        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            content = str(item.get("content") or "")
            item["preview"] = content[:240]
            item["score"] = float(item.get("score") or 0.0)
            items.append(item)
        return items, int(total)

    def rebuild(self) -> None:
        if not self._available:
            return
        with self.db.connect() as conn:
            conn.execute("DROP TABLE IF EXISTS chunks_fts")
        self._available = True
        self.ensure_index()

    @staticmethod
    def _terms_text(text: str) -> str:
        return " ".join(_terms(text or ""))

    @staticmethod
    def _match_query(query: str) -> str | None:
        terms = list(dict.fromkeys(_terms(query)))[:64]
        if not terms:
            return None
        return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)

    def _backfill(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute(
            "SELECT id, doc_id, doc_title, content, page_no, section_title, chunk_index "
            "FROM chunks ORDER BY doc_id, chunk_index"
        ).fetchall()
        for row in rows:
            searchable = " ".join(
                part for part in (row["doc_title"], row["section_title"], row["content"]) if part
            )
            conn.execute(
                "INSERT INTO chunks_fts"
                "(chunk_id, doc_id, doc_title, section_title, page_no, chunk_index, search_terms, content) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["id"],
                    row["doc_id"],
                    row["doc_title"] or "",
                    row["section_title"] or "",
                    row["page_no"] or 0,
                    row["chunk_index"],
                    self._terms_text(searchable),
                    row["content"] or "",
                ),
            )
