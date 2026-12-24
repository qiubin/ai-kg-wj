"""Regression tests for SQLite write-lock contention during concurrent extraction."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services import dict_candidates
from app.services.task_service import TaskService


def test_database_connect_sets_wal_and_30s_busy_timeout(tmp_path: Path) -> None:
    db = Database(tmp_path / "lock.db")
    with db.connect() as conn:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert str(journal).lower() == "wal"
    assert int(timeout) >= 30000

    # Exception inside connect() must roll back uncommitted changes cleanly.
    with pytest.raises(RuntimeError):
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO sys_configs(key, value, description, updated_at) VALUES (?, ?, ?, ?)",
                ("rollback_probe", "1", "", utc_now()),
            )
            raise RuntimeError("boom")
    with db.connect() as conn:
        assert conn.execute("SELECT value FROM sys_configs WHERE key = 'rollback_probe'").fetchone() is None


def test_list_jobs_does_not_fail_while_writer_holds_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db = Database(db_path)
    settings = Settings(data_dir=tmp_path, sqlite_path=db_path)
    TaskService._rescue_done = True
    TaskService._last_sweep = 0.0
    service = TaskService(db, settings, MagicMock(), MagicMock())
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs "
            "(id, doc_id, doc_ids_json, status, message, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("job_active", "doc1", '["doc1"]', "extracting", "running", now, now),
        )

    # Hold an exclusive write lock on a separate connection (simulating heavy persist).
    blocker = sqlite3.connect(db_path, isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        blocker.execute(
            "UPDATE knowledge_extraction_jobs SET message = 'writing' WHERE id = 'job_active'"
        )
        TaskService._last_sweep = 0.0
        # No stale jobs exist: list_jobs must complete immediately via WAL read without grabbing a write lock.
        start = time.perf_counter()
        jobs = service.list_jobs(limit=50)
        elapsed = time.perf_counter() - start
        assert len(jobs) == 1
        assert jobs[0]["id"] == "job_active"
        assert elapsed < 2.0
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()


def test_sweep_stale_jobs_defers_instead_of_500_when_locked(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs_stale.db"
    db = Database(db_path)
    settings = Settings(data_dir=tmp_path, sqlite_path=db_path)
    TaskService._rescue_done = True
    service = TaskService(db, settings, MagicMock(), MagicMock())
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs "
            "(id, doc_id, doc_ids_json, status, message, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("job_stale", "doc1", '["doc1"]', "extracting", "stuck", "2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )

    blocker = sqlite3.connect(db_path, isolation_level=None)
    orig_connect = db.connect

    def _short_timeout_connect():
        ctx = orig_connect()

        class _Wrapper:
            def __enter__(self):
                c = ctx.__enter__()
                c.execute("PRAGMA busy_timeout = 100")
                return c

            def __exit__(self, *args):
                return ctx.__exit__(*args)

        return _Wrapper()

    try:
        blocker.execute("BEGIN IMMEDIATE")
        blocker.execute("UPDATE sys_configs SET value = value WHERE 0")
        db.connect = _short_timeout_connect  # type: ignore[method-assign]
        TaskService._last_sweep = 0.0
        jobs = service.list_jobs(limit=50)
        assert len(jobs) == 1
        assert TaskService._last_sweep == 0.0
    finally:
        db.connect = orig_connect  # type: ignore[method-assign]
        blocker.execute("ROLLBACK")
        blocker.close()


def test_collect_document_succeeds_under_concurrent_writer(tmp_path: Path) -> None:
    db_path = tmp_path / "candidates.db"
    db = Database(db_path)
    now = utc_now()
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        conn.execute(
            "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
            "VALUES ('doc1', 'a.pdf', 'A', 'parsed', '/tmp/a.pdf', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
            "VALUES ('c1', 'doc1', 'A', '患者采集枸橼酸血浆进行检验。', 1, '检查', 0, '{}', ?)",
            (now,),
        )

    lock_acquired = threading.Event()
    errors: list[BaseException] = []

    def _hold_write_lock() -> None:
        conn = sqlite3.connect(db_path, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR REPLACE INTO sys_configs(key, value, description, updated_at) VALUES ('k', '1', '', ?)",
                (utc_now(),),
            )
            lock_acquired.set()
            time.sleep(0.6)
            conn.execute("COMMIT")
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            conn.close()

    holder = threading.Thread(target=_hold_write_lock)
    holder.start()
    assert lock_acquired.wait(timeout=5)
    try:
        nodes = [
            {
                "label": "LabSample",
                "name": "枸橼酸血浆",
                "candidate_category": "lab_sample",
                "evidence": "患者采集枸橼酸血浆进行检验。",
            }
        ]
        count = dict_candidates.collect_document(db, "doc1", nodes=nodes, job_id="job_concurrent")
        assert count == 1
    finally:
        holder.join(timeout=5)
    assert not errors
