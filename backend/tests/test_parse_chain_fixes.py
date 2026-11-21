"""回归测试：解析链路评审修复项。

覆盖：上传扩展名白名单、解析并发闸单例、GBK 解码回退、
parsing 状态重启救援、重复 parse 409。
"""

import tempfile
import unittest
import unittest.mock as mock
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException

from app.api import documents as docs_api
from app.clients.parser_client import ParserClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.parsing.text_engine import TextEngine
from app.services import document_service as ds_module
from app.services.document_service import ALLOWED_UPLOAD_SUFFIXES, DocumentService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


class UploadWhitelistTest(unittest.TestCase):
    def _service(self, tmp: str) -> DocumentService:
        ds_module._RESCUE_DONE = False
        settings = make_settings(Path(tmp))
        return DocumentService(Database(settings.sqlite_path), settings)

    def test_disallowed_suffix_rejected_without_landing_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp)
            for name in ("virus.exe", "script.py", "archive.zip", "noext"):
                with self.assertRaises(ValueError, msg=name):
                    service.create_document(name, None, BytesIO(b"data"))
            self.assertEqual(list((Path(tmp) / "uploads").iterdir()), [])

    def test_empty_filename_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp)
            with self.assertRaises(ValueError):
                service.create_document("unknown", None, BytesIO(b"data"))

    def test_allowed_suffixes_accepted_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self._service(tmp)
            doc = service.create_document(
                "Note.TXT", "text/plain", BytesIO("正文".encode("utf-8"))
            )
            self.assertEqual(doc["status"], "uploaded")
            self.assertEqual(
                {s.lower() for s in ALLOWED_UPLOAD_SUFFIXES},
                {".txt", ".md", ".csv", ".json", ".pdf", ".docx"},
            )


class GateSingletonTest(unittest.TestCase):
    def test_parser_client_instances_share_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            first = ParserClient(settings)
            second = ParserClient(settings)
            # 回归：多实例下 heavy/light 信号量必须是同一对象，否则并发闸失效
            self.assertIs(first.heavy_gate, second.heavy_gate)
            self.assertIs(first.light_gate, second.light_gate)
            self.assertIsNot(first.heavy_gate, first.light_gate)


class GbkDecodeTest(unittest.TestCase):
    def test_gbk_fallback_recovers_chinese_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gbk.txt"
            # GBK 编码的中文，同时是非法 UTF-8 序列
            path.write_bytes("中文医学文档内容".encode("gbk"))
            result = TextEngine(path).parse()
            self.assertIn("中文医学文档", result.text)
            self.assertNotIn("\ufffd", result.text)


class ParsingRescueTest(unittest.TestCase):
    def test_stale_parsing_marked_failed_on_next_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_module._RESCUE_DONE = False
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = DocumentService(db, settings)
            doc = service.create_document(
                "note.txt", "text/plain", BytesIO("正文内容".encode("utf-8"))
            )
            service._update_doc_status(doc["id"], "parsing", None)
            # 模拟重启：救援标志复位后新实例启动时接管滞留任务
            ds_module._RESCUE_DONE = False
            DocumentService(Database(settings.sqlite_path), settings)
            rescued = service.get_document(doc["id"])
            self.assertEqual(rescued["status"], "failed")
            self.assertIn("服务重启", rescued["error"] or "")

    def test_rescue_runs_only_once_per_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_module._RESCUE_DONE = False
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            DocumentService(db, settings)
            doc_id = "doc_rescue_once"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (doc_id, "note.txt", "note", "text/plain", "parsing", "x", utc_now(), utc_now()),
                )
            # 同进程内第二个实例不应再跑救援（否则会误杀在跑解析）
            DocumentService(Database(settings.sqlite_path), settings)
            with db.connect() as conn:
                status = conn.execute(
                    "SELECT status FROM documents WHERE id = ?", (doc_id,)
                ).fetchone()[0]
            self.assertEqual(status, "parsing")


class RepeatParseConflictTest(unittest.IsolatedAsyncioTestCase):
    async def test_parse_endpoint_returns_409_while_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_module._RESCUE_DONE = False
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = DocumentService(db, settings)
            doc = service.create_document(
                "note.txt", "text/plain", BytesIO(("正文内容" * 50).encode("utf-8"))
            )
            service._update_doc_status(doc["id"], "parsing", None)
            with mock.patch.object(
                docs_api, "get_document_service", return_value=service
            ), mock.patch.object(docs_api, "run_in_threadpool"):
                with self.assertRaises(HTTPException) as ctx:
                    await docs_api.parse_document(doc["id"], service=service)
            self.assertEqual(ctx.exception.status_code, 409)

    async def test_parse_endpoint_404_for_missing_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_module._RESCUE_DONE = False
            settings = make_settings(Path(tmp))
            service = DocumentService(Database(settings.sqlite_path), settings)
            with self.assertRaises(HTTPException) as ctx:
                await docs_api.parse_document("doc_missing", service=service)
            self.assertEqual(ctx.exception.status_code, 404)




class ParseLeftoverFixTest(unittest.TestCase):
    """解析链低危清理回归：降级丢弃页、框表+无框表并存、内层超时钳制。"""

    def test_docling_inner_timeout_clamped_below_outer(self):
        # 回归：内层 document_timeout 曾与外层守卫相等（300s），僵死线程
        # 可在外层放弃后仍持 heavy 闸。钳制：内层 = min(内层, 外层-30s) 且
        # 严格小于外层（外层可能被 .env 覆盖，不做绝对值断言）。
        settings = Settings()
        self.assertEqual(
            settings.parser_docling_document_timeout,
            min(
                settings.parser_docling_timeout_seconds,
                settings.parser_local_timeout_seconds - 30,
            ),
        )
        self.assertLess(
            settings.parser_docling_document_timeout,
            settings.parser_local_timeout_seconds,
        )
        settings.parser_local_timeout_seconds = 120
        settings.parser_docling_timeout_seconds = 300
        self.assertEqual(settings.parser_docling_document_timeout, 90)

    def test_dropped_pages_exempt_coverage_veto(self):
        from app.parsing.base import ParseBlock
        from app.parsing.quality import assess_quality, is_low_quality

        # 10 页读 9 丢 1（丢弃率 10% < 30% 上限）：小幅丢弃豁免一票否决。
        # 复查回归：2 页丢 1（50%）属灾难性缺页，会被 30% 上限拦截
        # （见 test_retest_fixes.DroppedPagesGateTest）。
        blocks = [
            ParseBlock(type="text", text="有效正文" * 100, page_no=p, order=p)
            for p in range(1, 10)
        ]
        quality = assess_quality(
            blocks, source_page_count=10, processed_page_count=9, failed_pages=[10]
        )
        self.assertTrue(is_low_quality(quality))
        dropped = assess_quality(
            blocks,
            source_page_count=10,
            processed_page_count=9,
            failed_pages=[10],
            dropped_pages=[10],
        )
        self.assertEqual(dropped["coverage_ratio"], 0.9)  # 诚实口径不变
        self.assertEqual(dropped["effective_coverage_ratio"], 1.0)
        self.assertFalse(is_low_quality(dropped))

    def test_fitz_failed_pages_dropped_when_docling_missing(self):
        import app.parsing.router as router_module
        from app.parsing.base import ParseBlock, ParseResult
        from app.parsing.router import ParseRouter

        class FakeFitz:
            name = "fitz-text"
            probe_result: dict = {}

            def __init__(self, file_path, mime_type=None, timeout_seconds=300):
                self.file_path = file_path

            def parse(self):
                return ParseResult(
                    title="guide",
                    blocks=[
                        ParseBlock(type="text", text=f"第{p}页正文。", page_no=p, order=p)
                        for p in range(1, 10)
                    ],
                    file_name="guide.pdf",
                    parser_name="fitz-text",
                    text="第一页正文。",
                    pages=[],
                    metadata={
                        "source_page_count": 10,
                        "processed_page_count": 9,
                        "failed_pages": [10],
                    },
                )

        import fitz as fitz_lib

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guide.pdf"
            doc = fitz_lib.open()
            for p in range(10):
                page = doc.new_page()
                page.insert_text(
                    (72, 100),
                    "第%d页有足够多的正常文字以便顺利通过文本层探测与低文字页阈值检查。" % (p + 1),
                    fontsize=12,
                    fontname="china-s",
                )
            doc.save(str(path))
            doc.close()

            settings = make_settings(Path(tmp))
            settings.parser_text_layer_min_chars_per_page = 1
            router = ParseRouter(settings)
            original = router_module.FitzEngine
            router_module.FitzEngine = FakeFitz
            try:
                with mock.patch.object(
                    ParseRouter, "_dependency_version", return_value="missing"
                ):
                    data = router.parse(path)
            finally:
                router_module.FitzEngine = original
            # docling 缺失：失败页降级丢弃（10% 丢弃率 < 30% 上限）不整档失败
            self.assertEqual(data["metadata"]["dropped_pages"], [10])
            self.assertFalse(data["quality"]["coverage_ratio"] >= 0.98)

    def test_page_tables_recovers_borderless_alongside_ruled(self):
        # 回归：同页框表+无框表并存时 `if not ruled` 短路，无框表漏恢复。
        import app.parsing.router as router_module
        from app.parsing.router import ParseRouter

        ruled_rect = (50.0, 100.0, 300.0, 300.0)
        borderless_rect = (50.0, 400.0, 300.0, 600.0)

        def fake_extract_ruled(pdf_path, page_no):
            return [(ruled_rect, [["指标", "值"], ["年龄", "60"]])]

        def fake_hline_regions(page, captions):
            return [ruled_rect, borderless_rect]

        def fake_caption_regions(page):
            return []

        calls: list[tuple[float, float, float, float]] = []

        def fake_lineless(pdf_path, page_no, recognizer, clip):
            calls.append(clip)
            return [[["药物", "剂量"], ["CCB", "5mg"]]]

        with mock.patch.object(router_module, "extract_ruled_tables", fake_extract_ruled), \
             mock.patch.object(router_module, "find_hline_regions", fake_hline_regions), \
             mock.patch.object(router_module, "find_caption_regions", fake_caption_regions), \
             mock.patch.object(router_module, "extract_lineless_tables", fake_lineless), \
             mock.patch.object(router_module, "find_caption_lines", return_value=[]), \
             mock.patch.object(router_module, "bind_caption", return_value=None), \
             mock.patch.object(router_module, "find_table_footnote", return_value=None):
            found = ParseRouter(Settings())._page_tables(
                Path("x.pdf"), 1, object(), recognizer=object()
            )
        methods = sorted(e["method"] for e in found)
        self.assertEqual(methods, ["local-model", "ruled"])
        # 只增量恢复未被 ruled 覆盖的区域。
        self.assertEqual(calls, [borderless_rect])

if __name__ == "__main__":
    unittest.main()
