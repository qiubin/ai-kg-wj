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

    def test_normalize_noise_idempotent_on_number_ranges(self):
        from app.parsing.base import normalize_noise

        for raw, expected in [
            ("4-8          8-12    8-12", "4-8 8-12 8-12"),
            ("0.5-1  5-10  5-14", "0.5-1 5-10 5-14"),
            ("31.0\n31.0~33.9\n34.0~36.9", "31.0\n31.0~33.9\n34.0~36.9"),
            ("2 0 2 4 年", "2024 年"),
            ("3. 1 基本原则", "3.1 基本原则"),
            ("每年有超过8\n0多万人", "每年有超过80多万人"),
        ]:
            once = normalize_noise(raw)
            twice = normalize_noise(once)
            self.assertEqual(once, expected)
            self.assertEqual(twice, expected, f"not idempotent on {raw!r}")

    def test_merge_paragraphs_updates_union_bbox(self):
        from app.parsing.base import BLOCK_TEXT, ParseBlock
        from app.parsing.fitz_engine import FitzEngine

        b1 = ParseBlock(
            type=BLOCK_TEXT, text="前半句内容没有结束", page_no=1, order=1,
            metadata={"bbox": [80.0, 100.0, 300.0, 112.0]},
        )
        b2 = ParseBlock(
            type=BLOCK_TEXT, text="后半句紧跟其后。", page_no=1, order=2,
            metadata={"bbox": [80.0, 118.0, 420.0, 130.0]},
        )
        merged = FitzEngine._merge_paragraphs([b1, b2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].metadata["bbox"], [80.0, 100.0, 420.0, 130.0])

    def test_infer_heading_level_hierarchy(self):
        from app.parsing.base import infer_heading_level

        self.assertEqual(infer_heading_level("一、初始诊断"), 1)
        self.assertEqual(infer_heading_level("（一）直接PCI适应证"), 2)
        self.assertEqual(infer_heading_level("1．症状和病史："), 3)
        self.assertEqual(infer_heading_level("3.1 基本原则"), 2)
        self.assertEqual(infer_heading_level("1.3.5 过量饮酒"), 3)
        self.assertEqual(infer_heading_level("4 溶栓治疗"), 1)

    def test_docling_skips_table_descendant_text_items(self):
        from app.parsing.base import BLOCK_TABLE, BLOCK_TEXT
        from app.parsing.docling_engine import DoclingEngine

        class FakeList:
            pass

        class FakeHeader:
            pass

        class FakeTable:
            prov = []

        class FakeText:
            prov = []
            def __init__(self, text):
                self.text = text

        class FakeDoc:
            pages = {}
            def iterate_items(self):
                return [
                    (FakeText("表前正文"), 1),
                    (FakeTable(), 1),
                    (FakeText("单元格重复1"), 2),
                    (FakeText("单元格重复2"), 3),
                    (FakeText("表后正文"), 1),
                ]

        eng = DoclingEngine(Path("dummy.pdf"))
        eng._table_to_matrix = lambda _item: [["列1", "列2"], ["值1", "值2"]]
        with mock.patch.object(
            DoclingEngine, "_doc_types", return_value=(FakeList, FakeHeader, FakeTable, FakeText)
        ):
            blocks, _ = eng._blocks_from_document(FakeDoc(), 0, 0, "")
        self.assertEqual([b.type for b in blocks], [BLOCK_TEXT, BLOCK_TABLE, BLOCK_TEXT])
        self.assertEqual([b.text for b in blocks if b.type == BLOCK_TEXT], ["表前正文", "表后正文"])

    def test_long_running_header_and_roster_filtered(self):
        from app.services.chunk_service import ChunkService

        svc = ChunkService(Settings(chunk_size=900, chunk_overlap=100))
        banner = (
            "Fifth Universal Definition of Myocardial Infarction "
            "(European Heart Journal; 2026 – doi: 10.1093/eurheartj/ehag101)"
        )
        bodies = [
            "急性ST段抬高型心肌梗死的初始诊断基于持续性缺血胸痛与心电图改变。",
            "院前及院内急救应尽量缩短心肌缺血总时间，尽快开通梗死相关动脉。",
            "发病12小时内且预计120分钟内能完成直接PCI的患者应首选直接PCI。",
            "溶栓治疗后60至90分钟应评估再通指标，包括ST段回落及胸痛缓解。",
            "急性期抗血小板治疗推荐阿司匹林联合替格瑞洛或氯吡格雷双联方案。",
            "出院后应长期开展心脏康复、戒烟及血压血脂血糖等二级预防管理。",
        ]
        blocks = []
        idx = 1
        for p, body in enumerate(bodies, start=1):
            blocks.append({"id": f"b{idx}", "type": "text", "page_no": p, "text": banner})
            idx += 1
            blocks.append({"id": f"b{idx}", "type": "text", "page_no": p, "text": body})
            idx += 1
        blocks.append({
            "id": f"b{idx}",
            "type": "text",
            "page_no": 6,
            "text": "指导专家：马根山（东南大学附属中大医院），徐标（南京大学医学院附属鼓楼医院），孔祥清（南京医科大学第一附属医院）",
        })
        idx += 1
        blocks.append({"id": f"b{idx}", "type": "heading", "page_no": 6, "text": "写作组成员"})
        idx += 1
        blocks.append({"id": f"b{idx}", "type": "text", "page_no": 6, "text": "陈纪言（广东省人民医院），高炜（北京大学第三医院）"})

        chunks = svc.build_chunks({"blocks": blocks, "metadata": {}}, doc_title="测试指南")
        joined = "\n".join(c.content for c in chunks)
        self.assertNotIn("European Heart Journal", joined)
        self.assertNotIn("马根山", joined)
        self.assertNotIn("陈纪言", joined)
        self.assertIn("急性ST段抬高型心肌梗死的初始诊断", joined)

    def test_splice_table_blocks_inserts_unmatched_by_y0(self):
        from app.parsing.base import BLOCK_TABLE, BLOCK_TEXT, ParseBlock
        from app.parsing.router import ParseRouter

        top = ParseBlock(type=BLOCK_TEXT, text="表前段落", page_no=1, order=1, metadata={"bbox": [80, 50, 500, 90]})
        bot = ParseBlock(type=BLOCK_TEXT, text="表后段落", page_no=1, order=2, metadata={"bbox": [80, 300, 500, 340]})
        tbl = ParseBlock(type=BLOCK_TABLE, text="表1", page_no=1, order=0, table=[["a", "b"], ["1", "2"]])
        entry = {"rect": (80.0, 150.0, 500.0, 240.0), "drop": [(80.0, 150.0, 500.0, 240.0)], "block": tbl}
        spliced = ParseRouter._splice_table_blocks([top, bot], {1: [entry]})
        self.assertEqual([b.text for b in spliced], ["表前段落", "表1", "表后段落"])


if __name__ == "__main__":
    unittest.main()
