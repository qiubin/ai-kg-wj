"""Tests for the L1 parsing layer: engines, router, cache, quality gate."""

import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.parsing.base import BLOCK_HEADING, BLOCK_TABLE, BLOCK_TEXT, ParseBlock
from app.parsing.cache import ParseCache
from app.parsing.docling_engine import DoclingEngine
from app.parsing.docx_engine import DocxEngine
from app.parsing.quality import assess_quality, is_low_quality
from app.parsing.router import ParseRouter
from app.parsing.text_engine import TextEngine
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


def build_docx(path: Path) -> None:
    import docx

    document = docx.Document()
    document.add_heading("药品说明书", level=1)
    document.add_paragraph("本品为阿莫西林胶囊。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "通用名"
    table.cell(0, 1).text = "阿莫西林"
    table.cell(1, 0).text = "规格"
    table.cell(1, 1).text = "0.25g"
    document.add_heading("适应症", level=2)
    document.add_paragraph("用于敏感菌所致的感染。")
    document.save(str(path))


class DocxEngineTest(unittest.TestCase):
    def test_preserves_heading_levels_tables_and_reading_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "label.docx"
            build_docx(path)
            result = DocxEngine(path).parse()

            headings = [b for b in result.blocks if b.type == BLOCK_HEADING]
            self.assertEqual(len(headings), 2)
            self.assertEqual(headings[0].text, "药品说明书")
            self.assertEqual(headings[0].level, 1)
            self.assertEqual(headings[1].text, "适应症")
            self.assertEqual(headings[1].level, 2)

            tables = [b for b in result.blocks if b.type == BLOCK_TABLE]
            self.assertEqual(len(tables), 1)
            self.assertEqual(tables[0].table[0], ["通用名", "阿莫西林"])

            # Reading order: heading -> paragraph -> table -> heading -> paragraph
            order = [b.order for b in result.blocks]
            self.assertEqual(order, sorted(order))
            texts = [b.text for b in result.blocks]
            self.assertTrue(any("阿莫西林胶囊" in t for t in texts))


class TextEngineTest(unittest.TestCase):
    def test_plain_text_becomes_single_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.md"
            path.write_text("# 标题\n\n正文内容", encoding="utf-8")
            result = TextEngine(path).parse()
            self.assertEqual(len(result.blocks), 1)
            self.assertIn("正文内容", result.text)


class ParseCacheTest(unittest.TestCase):
    def test_roundtrip_by_content_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = ParseCache(Path(tmp) / "cache")
            file_path = Path(tmp) / "a.txt"
            file_path.write_text("hello", encoding="utf-8")
            digest = ParseCache.content_hash(file_path)
            cache.put(digest, {"text": "hello"})
            self.assertEqual(cache.get(digest), {"text": "hello"})
            self.assertIsNone(cache.get("deadbeef"))

    def test_parser_profile_invalidates_cached_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "a.txt"
            file_path.write_text("hello", encoding="utf-8")
            first = ParseCache.cache_key(file_path, "parser-v1")
            second = ParseCache.cache_key(file_path, "parser-v2")
            self.assertNotEqual(first, second)


class DoclingContractTest(unittest.TestCase):
    def test_build_pages_keeps_missing_source_pages_visible(self):
        blocks = [
            ParseBlock(type=BLOCK_TEXT, text="page one", page_no=1, order=1),
            ParseBlock(type=BLOCK_TEXT, text="page three", page_no=3, order=2),
        ]
        pages = DoclingEngine._build_pages(blocks, source_page_count=5)
        self.assertEqual(len(pages), 5)
        self.assertEqual(pages[1]["page_no"], 2)
        self.assertEqual(pages[1]["text"], "")


class UploadLimitsTest(unittest.TestCase):
    def test_oversized_upload_is_rejected_and_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            settings.parser_max_upload_bytes = 4
            service = DocumentService(Database(settings.sqlite_path), settings)
            with self.assertRaises(ValueError):
                service.create_document("too-big.txt", "text/plain", BytesIO(b"12345"))
            self.assertEqual(list(settings.upload_dir.iterdir()), [])


class QualityTest(unittest.TestCase):
    def test_quality_scores_normal_and_garbled_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            good = Path(tmp) / "good.txt"
            good.write_text("这是一段正常的中文医学文档内容，包含足够多的字符用于质量评分。" * 5, encoding="utf-8")
            parsed = ParseRouter(settings).parse(good)
            self.assertTrue(parsed["quality"]["has_text"])
            self.assertFalse(is_low_quality(parsed["quality"]))

            # Garbled content must be a hard failure (no degraded output).
            garbled = Path(tmp) / "bad.txt"
            garbled.write_text("\ufffd\ufffd\ufffd\x00\x01" * 50, encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ParseRouter(settings).parse(garbled)

    def test_assess_quality_rejects_scanned_like_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.txt"
            path.write_text("\ufffd" * 300, encoding="utf-8")
            settings = make_settings(Path(tmp))
            quality = assess_quality(TextEngine(path).parse().blocks)
            self.assertTrue(is_low_quality(quality))

    def test_assess_quality_rejects_partial_page_coverage(self):
        blocks = [ParseBlock(type=BLOCK_TEXT, text="有效正文" * 100, page_no=1)]
        quality = assess_quality(
            blocks,
            source_page_count=10,
            processed_page_count=1,
            failed_pages=list(range(2, 11)),
        )
        self.assertEqual(quality["page_count"], 10)
        self.assertEqual(quality["coverage_ratio"], 0.1)
        self.assertEqual(quality["failed_pages"], list(range(2, 11)))
        self.assertTrue(is_low_quality(quality))


class RouterTest(unittest.IsolatedAsyncioTestCase):
    def test_unsupported_format_is_a_hard_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            path = Path(tmp) / "archive.zip"
            path.write_bytes(b"PK\x03\x04")
            with self.assertRaises(RuntimeError):
                ParseRouter(settings).parse(path)

    async def test_cache_hits_skip_reparse(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            path = Path(tmp) / "a.txt"
            path.write_text("内容缓存测试" * 30, encoding="utf-8")
            router = ParseRouter(settings)
            first = router.parse(path)
            second = router.parse(path)  # should hit cache
            self.assertEqual(first["text"], second["text"])
            self.assertEqual(first["metadata"]["parser_contract_version"], "zoe-cdss-knowledge-v1")


if __name__ == "__main__":
    unittest.main()
