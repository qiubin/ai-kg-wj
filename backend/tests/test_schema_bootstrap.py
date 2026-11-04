import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.schema import ensure_once
from app.services.knowledge_center_service import KnowledgeCenterService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


class SchemaBootstrapTest(unittest.TestCase):
    def test_ensure_once_runs_once_per_database_namespace(self):
        calls: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.db"
            ensure_once(path, "first", lambda: calls.append("first"))
            ensure_once(path, "first", lambda: calls.append("first"))
            ensure_once(path, "second", lambda: calls.append("second"))
        self.assertEqual(calls, ["first", "second"])

    def test_schema_bootstrap_does_not_auto_activate_pending_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO knowledge_items("
                    "id, doc_id, title, knowledge_type, template_id, content_json, "
                    "status, quality_score, quality_flags, created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "item_pending",
                        "doc_pending",
                        "待审核条目",
                        "1",
                        "tpl_disease",
                        "{}",
                        "pending",
                        0.7,
                        "[]",
                        now,
                        now,
                    ),
                )

            # Re-run the bootstrap body directly: the one-time guard would
            # normally skip it on a second service construction, but the body
            # itself must also preserve the review queue.
            service._ensure_tables()

            with db.connect() as conn:
                status = conn.execute(
                    "SELECT status FROM knowledge_items WHERE id = 'item_pending'"
                ).fetchone()["status"]
            self.assertEqual(status, "pending")


if __name__ == "__main__":
    unittest.main()
