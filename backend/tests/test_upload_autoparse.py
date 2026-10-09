"""Tests: upload triggers background parse+chunk (decoupled from extraction)."""

import asyncio
import tempfile
import unittest
import unittest.mock as mock
from io import BytesIO
from pathlib import Path

from app.api import documents as docs_api
from app.core.config import Settings
from app.db.database import Database
from app.services.chunk_service import CHUNKER_VERSION
from app.services.document_service import DocumentService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


class UploadAutoParseTest(unittest.IsolatedAsyncioTestCase):
    async def test_upload_starts_background_parse_and_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            service = DocumentService(Database(settings.sqlite_path), settings)
            doc = service.create_document(
                "note.txt",
                "text/plain",
                BytesIO(("这是一段测试正文内容，用于验证上传后自动分块。" * 30).encode("utf-8")),
            )
            self.assertEqual(doc["status"], "uploaded")

            with mock.patch.object(docs_api, "get_db", return_value=Database(settings.sqlite_path)), \
                 mock.patch.object(docs_api, "get_settings", return_value=settings):
                docs_api._start_background_parse(doc["id"])
                current = None
                for _ in range(200):
                    await asyncio.sleep(0.05)
                    current = service.get_document(doc["id"])
                    if current["status"] in ("parsed", "failed"):
                        break

            self.assertIsNotNone(current)
            self.assertEqual(current["status"], "parsed", current.get("error"))
            self.assertGreater(current["chunk_count"], 0)
            chunks = service.get_chunks(doc["id"])
            self.assertEqual(len(chunks), current["chunk_count"])
            self.assertEqual(chunks[0]["metadata"]["chunker_version"], CHUNKER_VERSION)

    async def test_duplicate_start_does_not_spawn_second_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            service = DocumentService(Database(settings.sqlite_path), settings)
            doc = service.create_document(
                "note.txt", "text/plain", BytesIO(("正文内容" * 50).encode("utf-8"))
            )
            with mock.patch.object(docs_api, "get_db", return_value=Database(settings.sqlite_path)), \
                 mock.patch.object(docs_api, "get_settings", return_value=settings):
                docs_api._start_background_parse(doc["id"])
                docs_api._start_background_parse(doc["id"])  # ignored
                for _ in range(200):
                    await asyncio.sleep(0.05)
                    current = service.get_document(doc["id"])
                    if current["status"] in ("parsed", "failed"):
                        break
            self.assertEqual(current["status"], "parsed")
            self.assertNotIn(doc["id"], docs_api._parse_tasks)


if __name__ == "__main__":
    unittest.main()
