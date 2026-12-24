import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from app.core.config import get_settings


def utc_now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def register_evidence_checks(conn: sqlite3.Connection) -> None:
    from app.services.clinical_support import eligible

    from app.services.recommendation_evidence import live_context_flags

    def context_issue(raw, kind, doc_id, start, end, props):
        return bool(live_context_flags(conn, kind, doc_id, start, end, raw, props))

    def supported(raw, kind, doc_id, start, end, props):
        return eligible(raw, kind) and not context_issue(raw, kind, doc_id, start, end, props)

    conn.create_function("kg_context_issue", 6, context_issue)

    conn.create_function("kg_supported", 2, eligible, deterministic=True)
    conn.create_function("kg_supported", 6, supported)


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        register_evidence_checks(conn)
        try:
            # Match connect(timeout=30): wait up to 30s for concurrent writers
            # instead of clamping back down to 5s.
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.connect() as conn:
            # WAL is persistent in the database header; setting it once here
            # avoids a schema/journal check on every single connection.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    title TEXT NOT NULL,
                    mime_type TEXT,
                    status TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    parsed_path TEXT,
                    parse_quality_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    doc_title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    page_no INTEGER,
                    section_title TEXT,
                    chunk_index INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS eval_cases (
                    id TEXT PRIMARY KEY,
                    question TEXT NOT NULL,
                    expected_doc TEXT,
                    expected_keywords_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS query_logs (
                    id TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    answer TEXT,
                    top_k INTEGER NOT NULL,
                    citations_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sys_configs (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS extraction_cache (
                    cache_key TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(doc_id, chunk_index);
                CREATE INDEX IF NOT EXISTS idx_chunks_created_at ON chunks(created_at);
                CREATE INDEX IF NOT EXISTS idx_extraction_cache_created ON extraction_cache(created_at);
                """
            )
            # Idempotent migration for existing SQLite databases.
            doc_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(documents)").fetchall()
            }
            if "parse_quality_json" not in doc_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN parse_quality_json TEXT")

            # Backfill legacy parse_quality_json and extraction_blocked gate so direct
            # SQL consumers of `extraction_chunks` enforce the same gate as DocumentService.
            self._backfill_parse_quality_gates(conn)

            # Recreate view after column migration so schema upgrades refresh its logic.
            conn.executescript(
                """
                DROP VIEW IF EXISTS extraction_chunks;
                CREATE VIEW extraction_chunks AS
                    SELECT c.id, c.doc_id, c.doc_title, c.content, c.page_no, c.chunk_index,
                           CASE WHEN json_extract(c.metadata_json, '$.matched_source_page') IS NULL
                                THEN c.section_title ELSE '' END AS section_title,
                           c.metadata_json, c.created_at
                    FROM chunks AS c JOIN documents AS d ON d.id = c.doc_id
                    WHERE CASE
                        WHEN NOT json_valid(c.metadata_json) THEN 0
                        WHEN d.parse_quality_json IS NOT NULL AND NOT json_valid(d.parse_quality_json) THEN 0
                        WHEN json_extract(d.parse_quality_json, '$.extraction_blocked') = 1 THEN 0
                        WHEN json_extract(d.parse_quality_json, '$.extraction_scope.mode') = 'partial'
                            THEN coalesce(json_extract(c.metadata_json, '$.extraction_eligible'), 0)
                        WHEN d.parse_quality_json IS NOT NULL
                             AND json_extract(d.parse_quality_json, '$.extraction_blocked') IS NULL
                             AND (
                                 coalesce(json_extract(d.parse_quality_json, '$.flat_table_count'), 0) > 0
                                 OR coalesce(json_array_length(d.parse_quality_json, '$.dropped_pages'), 0) > 0
                                 OR coalesce(json_array_length(d.parse_quality_json, '$.failed_pages'), 0) > 0
                                 OR (
                                     json_extract(d.parse_quality_json, '$.coverage_ratio') IS NOT NULL
                                     AND json_extract(d.parse_quality_json, '$.coverage_ratio') < 0.98
                                 )
                             ) THEN 0
                        ELSE coalesce(json_extract(c.metadata_json, '$.extraction_eligible'), 1)
                    END = 1;
                """
            )

    @classmethod
    def _backfill_parse_quality_gates(cls, conn: sqlite3.Connection) -> None:
        from app.parsing.diagnostics import update_extraction_gate

        # 1. Documents with parse_quality_json present but missing extraction_blocked.
        rows = conn.execute(
            """
            SELECT id, parse_quality_json FROM documents
            WHERE parse_quality_json IS NOT NULL
              AND json_valid(parse_quality_json)
              AND json_extract(parse_quality_json, '$.extraction_blocked') IS NULL
            """
        ).fetchall()
        for row in rows:
            quality = cls.json_loads(row["parse_quality_json"], {})
            if isinstance(quality, dict) and quality:
                update_extraction_gate(quality)
                conn.execute(
                    "UPDATE documents SET parse_quality_json = ? WHERE id = ?",
                    (cls.json_dumps(quality), row["id"]),
                )

        # 2. Historical documents whose parse_quality lived only in chunk 0 metadata.
        legacy_rows = conn.execute(
            """
            SELECT d.id, c.metadata_json
            FROM documents d
            JOIN chunks c ON c.doc_id = d.id
            WHERE d.parse_quality_json IS NULL
              AND c.chunk_index = (SELECT MIN(chunk_index) FROM chunks WHERE doc_id = d.id)
              AND json_valid(c.metadata_json)
              AND json_extract(c.metadata_json, '$.parse_quality') IS NOT NULL
            """
        ).fetchall()
        for row in legacy_rows:
            meta = cls.json_loads(row["metadata_json"], {})
            quality = meta.get("parse_quality") if isinstance(meta, dict) else None
            if isinstance(quality, dict) and quality:
                update_extraction_gate(quality)
                conn.execute(
                    "UPDATE documents SET parse_quality_json = ? WHERE id = ?",
                    (cls.json_dumps(quality), row["id"]),
                )

    @staticmethod
    def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return dict(row)

    @staticmethod
    def json_dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def json_loads(value: str | None, default: Any = None) -> Any:
        if not value:
            return default
        return json.loads(value)


_db_instance: Database | None = None


def get_db() -> Database:
    global _db_instance
    if _db_instance is None:
        _db_instance = Database(get_settings().sqlite_path)
    return _db_instance
