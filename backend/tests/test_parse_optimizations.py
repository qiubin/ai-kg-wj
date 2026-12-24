"""Tests for CPU-only document parsing optimizations.

Covers:
1. StructureService >150 heading review & overflow preservation + PDF TOC hints.
2. PDF native TOC extraction & heading enrichment.
3. Digital PDF vector-text token mapping for borderless tables (bypassing OCR).
4. Cross-page continuation table merging & broken paragraph stitching.
5. Quality gate accounting for merged multi-page blocks.
6. Chunker: appendix recovery after references, page_no=None guard, oversized
   table splitting with repeated headers, section_path, bboxes, MD pipe tables.
7. DOCX text box extraction & pipe escaping in markdown tables.
8. DB parse_quality_json persistence & async/sync POST /parse endpoint.
9. Cloud parser cache + quality gate parity.
10. SubprocessParseRunner isolated PDF parse & hard-kill timeout.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import unittest.mock as mock
from io import BytesIO
from pathlib import Path

from app.api import documents as docs_api
from app.clients.parser_client import ParserClient
from app.core.config import Settings
from app.db.database import Database
from app.parsing.base import BLOCK_HEADING, BLOCK_TABLE, BLOCK_TEXT, ParseBlock, ParseResult
from app.parsing.docx_engine import DocxEngine
from app.parsing.postprocess import (
    apply_pdf_toc,
    extract_pdf_toc,
    merge_cross_page_paragraphs,
    merge_cross_page_tables,
    postprocess_parse_result,
)
from app.parsing.quality import assess_quality
from app.parsing.table_rec import LinelessRecognizer, extract_pdf_vector_tokens
from app.parsing.worker import SubprocessParseRunner
from app.services import document_service as ds_module
from app.services.chunk_service import CHUNKER_VERSION, ChunkService, heading_key
from app.services.document_service import DocumentService
from app.services.structure_service import StructureService


def make_settings(root: Path, **overrides) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        **overrides,
    )
    settings.ensure_dirs()
    return settings


class _EchoLightLLM:
    def __init__(self, model: str = "light-opt"):
        self.model = model
        self.calls: list[str] = []

    def light_model(self) -> str:
        return self.model

    def api_url(self) -> str:
        return "http://fake.local/v1"

    async def _chat(self, prompt: str, **_: object) -> str:
        import re

        self.calls.append(prompt)
        listing = prompt.split("要求：", 1)[0]
        texts = re.findall(r"^\d+\. (.+)$", listing, re.MULTILINE)
        return json.dumps(
            {"headings": [{"text": t, "level": 2} for t in texts]},
            ensure_ascii=False,
        )


class StructureLongDocTest(unittest.IsolatedAsyncioTestCase):
    async def test_reviews_over_150_headings_without_truncating(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            llm = _EchoLightLLM()
            service = StructureService(settings, llm)
            blocks = [
                {"type": "heading", "page_no": i // 5 + 1, "text": f"1.{i} 第{i}节临床要点"}
                for i in range(1, 201)
            ]
            confirmed = await service.confirm_headings({"title": "长指南", "blocks": blocks})
            self.assertIsNotNone(confirmed)
            self.assertEqual(len(confirmed), 200)
            self.assertIn(heading_key("1.200 第200节临床要点"), confirmed)
            self.assertEqual(len(llm.calls), 4)  # 200 / 60 = 4 slices

    async def test_overflow_beyond_cap_is_preserved_not_silently_demoted(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp), parser_structure_review_max_candidates=150)
            llm = _EchoLightLLM()
            service = StructureService(settings, llm)
            blocks = [
                {"type": "heading", "page_no": 1, "text": f"2.{i} 章节标题{i}"}
                for i in range(1, 171)
            ]
            confirmed = await service.confirm_headings({"title": "超长书", "blocks": blocks})
            self.assertIsNotNone(confirmed)
            # First 150 reviewed by LLM, last 20 preserved deterministically.
            self.assertEqual(len(confirmed), 170)
            self.assertIn(heading_key("2.170 章节标题170"), confirmed)


class PdfTocAndPostprocessTest(unittest.TestCase):
    def test_extract_and_apply_pdf_toc(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "toc_guide.pdf"
            doc = fitz.open()
            p1 = doc.new_page()
            p1.insert_text((72, 100), "一、概述", fontsize=14, fontname="china-s")
            p2 = doc.new_page()
            p2.insert_text((72, 100), "治疗原则", fontsize=12, fontname="china-s")
            doc.set_toc([[1, "一、概述", 1], [2, "治疗原则", 2]])
            doc.save(str(pdf_path))
            doc.close()

            toc = extract_pdf_toc(pdf_path)
            self.assertEqual(len(toc), 2)
            self.assertEqual(toc[1], {"level": 2, "title": "治疗原则", "page_no": 2})

            blocks = [
                ParseBlock(type=BLOCK_HEADING, text="一、概述", page_no=1, level=3, order=1),
                ParseBlock(type=BLOCK_TEXT, text="治疗原则", page_no=2, level=0, order=2),
            ]
            updated = apply_pdf_toc(blocks, toc)
            self.assertEqual(updated, 2)
            self.assertEqual(blocks[0].level, 1)
            self.assertEqual(blocks[1].type, BLOCK_HEADING)
            self.assertEqual(blocks[1].level, 2)

    def test_merge_cross_page_tables_dedups_repeated_header_and_skips_page_num(self):
        t1 = ParseBlock(
            type=BLOCK_TABLE,
            text="表3 常用降压药剂量",
            page_no=2,
            order=1,
            table=[["药名", "剂量"], ["氨氯地平", "5mg"]],
            metadata={"bbox": [40, 500, 550, 760]},
        )
        page_num = ParseBlock(type=BLOCK_TEXT, text="· 3 ·", page_no=3, order=2)
        t2 = ParseBlock(
            type=BLOCK_TABLE,
            text="表3（续）",
            page_no=3,
            order=3,
            table=[["药名", "剂量"], ["硝苯地平", "30mg"], ["氯沙坦", "50mg"]],
            metadata={"bbox": [40, 80, 550, 300], "table_footnote": "注：每日一次口服。"},
        )
        t3 = ParseBlock(
            type=BLOCK_TABLE,
            text="表4 其他指标",
            page_no=4,
            order=4,
            table=[["指标", "范围"], ["血钾", "3.5-5.5"]],
        )
        merged, count = merge_cross_page_tables([t1, page_num, t2, t3])
        self.assertEqual(count, 1)
        self.assertEqual(len(merged), 2)
        self.assertEqual(
            merged[0].table,
            [["药名", "剂量"], ["氨氯地平", "5mg"], ["硝苯地平", "30mg"], ["氯沙坦", "50mg"]],
        )
        self.assertEqual(merged[0].metadata["page_range"], [2, 3])
        self.assertEqual(merged[0].metadata["merged_from_pages"], [2, 3])
        self.assertEqual(merged[0].metadata["table_footnote"], "注：每日一次口服。")
        # Quality gate must credit page 3 as covered even though its block merged into page 2.
        q = assess_quality(merged, source_page_count=4, processed_page_count=4)
        self.assertLessEqual(q["empty_page_ratio"], 0.25)

    def test_merge_cross_page_paragraphs(self):
        p1 = ParseBlock(
            type=BLOCK_TEXT,
            text="急性心肌梗死患者应在发病后尽早评估再灌注策略，并结合患者",
            page_no=1,
            section_title="诊断",
            order=1,
            metadata={"bbox": [50, 700, 540, 760]},
        )
        divider = ParseBlock(type=BLOCK_TEXT, text="2", page_no=2, order=2)
        p2 = ParseBlock(
            type=BLOCK_TEXT,
            text="症状持续时间及医院导管室条件选择直接PCI或溶栓治疗。",
            page_no=2,
            section_title="诊断",
            order=3,
            metadata={"bbox": [50, 80, 540, 120]},
        )
        p3 = ParseBlock(
            type=BLOCK_TEXT,
            text="另一段独立的新句子开始。",
            page_no=3,
            section_title="诊断",
            order=4,
        )
        stitched, count = merge_cross_page_paragraphs([p1, divider, p2, p3])
        self.assertEqual(count, 1)
        self.assertEqual(len(stitched), 2)
        self.assertIn("结合患者症状持续时间", stitched[0].text)
        self.assertEqual(stitched[0].metadata["page_range"], [1, 2])
        self.assertEqual(len(stitched[0].metadata["bboxes"]), 2)


class VectorTableTokenTest(unittest.TestCase):
    def test_extract_pdf_vector_tokens_maps_coordinates_and_skips_ocr(self):
        import fitz

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 120), "降压药物", fontsize=10, fontname="china-s")
        page.insert_text((260, 120), "推荐剂量", fontsize=10, fontname="china-s")
        page.insert_text((60, 150), "硝酸甘油", fontsize=10, fontname="china-s")
        page.insert_text((260, 150), "5~100 ug/min", fontsize=10, fontname="helv")
        rect = fitz.Rect(50, 100, 450, 180)
        pix = page.get_pixmap(dpi=200, clip=rect)
        tokens = extract_pdf_vector_tokens(page, rect, pix.width, pix.height, dpi=200)
        doc.close()

        self.assertIsNotNone(tokens)
        texts = [t[1] for t in tokens]
        self.assertTrue(any("硝酸甘油" in t for t in texts))
        self.assertTrue(any("5~100" in t for t in texts))
        # Each box must be (4, 2) pixel-space array within image bounds.
        for box, _text, score in tokens:
            self.assertEqual(box.shape, (4, 2))
            self.assertEqual(score, 1.0)
            self.assertGreaterEqual(float(box[0][0]), 0.0)
            self.assertLessEqual(float(box[2][0]), float(pix.width) + 1e-3)

    def test_lineless_recognizer_skips_rapidocr_when_vector_tokens_supplied(self):
        import numpy as np

        rec = LinelessRecognizer()

        class FakeLORE:
            def __init__(self):
                self.received_pairs = None

            def __call__(self, img, ocr_result=None):
                self.received_pairs = ocr_result

                class Out:
                    pred_html = "<table><tr><td>药名</td><td>剂量</td></tr><tr><td>硝酸甘油</td><td>0.5mg</td></tr></table>"

                return Out()

        fake_lore = FakeLORE()
        rec._rec = fake_lore
        rec._np = np
        # If RapidOCR were called, this would blow up the test.
        rec._ensure_ocr = mock.Mock(side_effect=AssertionError("RapidOCR must not run when vector tokens are given"))

        img = np.zeros((100, 200, 3), dtype=np.uint8)
        pairs = [[np.array([[0, 0], [50, 0], [50, 20], [0, 20]], dtype=np.float32), "硝酸甘油", 1.0]]
        matrix = rec.recognize(img, ocr_result=pairs)
        self.assertEqual(matrix, [["药名", "剂量"], ["硝酸甘油", "0.5mg"]])
        self.assertIs(fake_lore.received_pairs, pairs)


class ChunkerUpgradeV9Test(unittest.TestCase):
    def setUp(self):
        self.chunker = ChunkService(Settings(chunk_size=900, chunk_overlap=100))

    def test_appendix_after_references_is_preserved(self):
        blocks = [
            {"id": "b1", "type": "heading", "page_no": 1, "level": 1, "text": "一、诊断标准"},
            {"id": "b2", "type": "text", "page_no": 1, "text": "诊室血压达到诊断阈值即可确诊高血压。"},
            {"id": "b3", "type": "text", "page_no": 2, "text": "继续说明生活方式干预方案与随访周期。"},
            {"id": "b4", "type": "heading", "page_no": 3, "level": 1, "text": "参考文献"},
            {"id": "b5", "type": "text", "page_no": 3, "text": "[1] Smith J. Hypertension 2023; 41:1-10."},
            {"id": "b6", "type": "heading", "page_no": 4, "level": 1, "text": "附录1 心血管危险分层量表"},
            {"id": "b7", "type": "table", "page_no": 4, "text": "附表1 分层表", "table": [["分级", "标准"], ["高危", "合并糖尿病"]]},
        ]
        chunks = self.chunker.build_chunks({"blocks": blocks}, "指南")
        joined = "\n".join(c.content for c in chunks)
        self.assertNotIn("Smith J.", joined)
        self.assertIn("附录1 心血管危险分层量表", joined)
        self.assertIn("合并糖尿病", joined)
        self.assertEqual(chunks[0].metadata["chunker_version"], CHUNKER_VERSION)

    def test_page_no_none_does_not_crash_reference_check(self):
        blocks = [
            {"id": "b1", "type": "text", "page_no": None, "text": "第一段正常文本内容长度足够。"},
            {"id": "b2", "type": "heading", "page_no": None, "text": "参考文献"},
            {"id": "b3", "type": "text", "page_no": None, "text": "正文提及参考文献\n参考文献"},
        ]
        chunks = self.chunker.build_chunks({"blocks": blocks}, "指南")
        self.assertTrue(chunks)

    def test_oversized_table_splits_repeating_caption_header_and_footnote(self):
        rows = [["药物名称", "推荐剂量与用法说明", "主要适应证与禁忌证描述"]]
        for i in range(45):
            rows.append([
                f"心血管常用药物{i:02d}",
                f"起始剂量 {i + 1}.5 mg 每日一次口服，必要时滴定至 {(i + 1) * 2} mg 维持治疗",
                f"适用于高血压合并靶器官损害及心力衰竭患者第 {i} 类人群长期规范管理",
            ])
        blocks = [
            {
                "id": "tbl_big",
                "type": "table",
                "page_no": 5,
                "text": "表10 常用降压药物汇总",
                "table": rows,
                "metadata": {
                    "content_type": "table",
                    "table_footnote": "注：肾功能不全患者需减量。",
                    "bbox": [40, 80, 550, 760],
                },
            }
        ]
        chunker = ChunkService(Settings(chunk_size=600, chunk_overlap=80, parser_max_table_chunk_chars=1200))
        chunks = chunker.build_chunks({"blocks": blocks}, "指南")
        self.assertGreater(len(chunks), 1)
        for idx, ch in enumerate(chunks, start=1):
            self.assertEqual(ch.content_type, "table")
            self.assertIn(f"(第{idx}/{len(chunks)}部分)", ch.content)
            self.assertIn("药物名称\t推荐剂量与用法说明\t主要适应证与禁忌证描述", ch.content)
            self.assertIn("注：肾功能不全患者需减量。", ch.content)
            self.assertEqual(ch.metadata["table_part"], idx)
            self.assertEqual(ch.metadata["table_parts_total"], len(chunks))
            self.assertTrue(ch.metadata.get("bboxes"))

    def test_section_path_and_bboxes_and_markdown_table(self):
        blocks = [
            {"id": "b1", "type": "heading", "page_no": 1, "level": 1, "text": "一、诊断", "metadata": {"bbox": [50, 50, 300, 70]}},
            {"id": "b2", "type": "heading", "page_no": 1, "level": 2, "text": "（一）实验室检查", "metadata": {"bbox": [50, 80, 300, 100]}},
            {
                "id": "b3",
                "type": "text",
                "page_no": 1,
                "text": "关键指标如下：\n| 指标 | 阈值 |\n| --- | --- |\n| cTnI | >99th |\n| BNP | >100 |",
                "metadata": {"bbox": [50, 110, 500, 220]},
            },
        ]
        chunks = self.chunker.build_chunks({"blocks": blocks}, "指南")
        table_chunks = [c for c in chunks if c.content_type == "table"]
        self.assertEqual(len(table_chunks), 1)
        self.assertIn("cTnI\t>99th", table_chunks[0].content)
        self.assertEqual(table_chunks[0].metadata["section_path"], ["一、诊断", "（一）实验室检查"])
        text_chunks = [c for c in chunks if c.content_type == "text"]
        self.assertTrue(text_chunks[0].metadata.get("bboxes"))


class DocxTextboxAndMarkdownTest(unittest.TestCase):
    def test_docx_extracts_textbox_and_escapes_pipe_in_table(self):
        import docx
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "callout.docx"
            document = docx.Document()
            p = document.add_paragraph("")
            txbx_xml = (
                f'<w:r {nsdecls("w")}>'
                '<w:drawing><w:txbxContent><w:p><w:r><w:t>推荐要点：阿司匹林负荷量300mg</w:t></w:r></w:p></w:txbxContent></w:drawing>'
                "</w:r>"
            )
            p._element.append(parse_xml(txbx_xml))
            tbl = document.add_table(rows=2, cols=2)
            tbl.cell(0, 0).text = "项目"
            tbl.cell(0, 1).text = "A|B标准"
            tbl.cell(1, 0).text = "肌钙蛋白"
            tbl.cell(1, 1).text = "升高"
            document.save(str(path))

            result = DocxEngine(path).parse()
            self.assertIn("阿司匹林负荷量300mg", result.text)
            self.assertIn("A\\|B标准", result.markdown)


class AsyncParseAndMetadataStorageTest(unittest.IsolatedAsyncioTestCase):
    async def test_parse_quality_stored_on_documents_table_and_async_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_module._RESCUE_DONE = False
            settings = make_settings(Path(tmp), parser_subprocess_enabled=False)
            db = Database(settings.sqlite_path)
            service = DocumentService(db, settings)
            doc = service.create_document(
                "guide.txt",
                "text/plain",
                BytesIO(("高血压防治指南正文测试内容，包含足够文字用于通过质量检查。" * 15).encode("utf-8")),
            )

            # Default POST /parse returns status=parsing immediately and runs in background.
            with mock.patch.object(docs_api, "get_db", return_value=db), \
                 mock.patch.object(docs_api, "get_settings", return_value=settings):
                resp = await docs_api.parse_document(doc["id"], sync=False, service=service)
                self.assertEqual(resp["status"], "parsing")
                for _ in range(200):
                    await asyncio.sleep(0.05)
                    cur = service.get_document(doc["id"])
                    if cur["status"] in ("parsed", "failed"):
                        break

            self.assertEqual(cur["status"], "parsed", cur.get("error"))
            self.assertIsInstance(cur.get("parse_quality"), dict)
            self.assertGreater(cur["parse_quality"]["score"], 0.3)
            with db.connect() as conn:
                raw = conn.execute(
                    "SELECT parse_quality_json FROM documents WHERE id = ?", (doc["id"],)
                ).fetchone()[0]
            self.assertIsNotNone(raw)
            self.assertGreater(json.loads(raw)["char_count"], 100)


class CloudParityAndSubprocessWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_cloud_parser_enforces_quality_gate_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp), parser_api_url="http://fake-cloud/parse")
            client = ParserClient(settings)
            good_path = Path(tmp) / "good.txt"
            good_path.write_text("有效中文医学文档内容" * 30, encoding="utf-8")

            calls = 0

            class FakeResp:
                def __init__(self, payload):
                    self._payload = payload

                def raise_for_status(self):
                    return None

                def json(self):
                    return self._payload

            class FakeAsyncClient:
                def __init__(self, payload):
                    self._payload = payload

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def post(self, *args, **kwargs):
                    nonlocal calls
                    calls += 1
                    return FakeResp(self._payload)

            good_payload = {"text": "高血压临床指南诊断与治疗规范。" * 25, "pages": [{"page_no": 1, "text": "高血压临床指南诊断与治疗规范。" * 25}]}
            with mock.patch("app.clients.parser_client.httpx.AsyncClient", return_value=FakeAsyncClient(good_payload)):
                first = await client.parse(good_path)
                second = await client.parse(good_path)
            self.assertEqual(calls, 1)
            self.assertEqual(first["text"], second["text"])

            # Garbled cloud response must fail quality gate.
            bad_path = Path(tmp) / "bad.txt"
            bad_path.write_text("different content", encoding="utf-8")
            bad_payload = {"text": "\ufffd" * 300, "pages": [{"page_no": 1, "text": "\ufffd" * 300}]}
            with mock.patch("app.clients.parser_client.httpx.AsyncClient", return_value=FakeAsyncClient(bad_payload)):
                with self.assertRaises(RuntimeError):
                    await client.parse(bad_path)

    def test_subprocess_runner_parses_pdf_in_isolated_process(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp), parser_text_layer_min_chars_per_page=10)
            pdf_path = Path(tmp) / "sample.pdf"
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text(
                (72, 100),
                "一、高血压诊断标准\n诊室收缩压高于140mmHg或舒张压高于90mmHg。" * 8,
                fontsize=12,
                fontname="china-s",
            )
            doc.save(str(pdf_path))
            doc.close()

            runner = SubprocessParseRunner(max_tasks=2)
            try:
                data = runner.parse(settings, pdf_path, timeout_seconds=30)
                self.assertIn("高血压诊断标准", data["text"])
                self.assertEqual(data["metadata"]["parser_contract_version"], "zoe-cdss-knowledge-v1")
            finally:
                runner.shutdown()

    def test_subprocess_runner_hard_kills_on_timeout_and_recovers(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp), parser_text_layer_min_chars_per_page=10)
            pdf_path = Path(tmp) / "recover.pdf"
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text(
                (72, 100),
                "二、治疗方案\n阿司匹林联合氯吡格雷抗血小板治疗。" * 8,
                fontsize=12,
                fontname="china-s",
            )
            doc.save(str(pdf_path))
            doc.close()

            runner = SubprocessParseRunner(max_tasks=5)
            try:
                # Start worker first, then simulate an immediate timeout (0.0001s)
                # and verify the worker PID is killed and replaced on the next parse.
                first = runner.parse(settings, pdf_path, timeout_seconds=30)
                self.assertIn("治疗方案", first["text"])
                old_pid = runner._proc.pid
                with mock.patch.object(runner._conn, "poll", return_value=False):
                    with self.assertRaises(TimeoutError):
                        runner.parse(settings, pdf_path, timeout_seconds=1)
                self.assertIsNone(runner._proc)
                # Subsequent parse spawns a fresh worker and succeeds cleanly.
                second = runner.parse(settings, pdf_path, timeout_seconds=30)
                self.assertIn("治疗方案", second["text"])
                self.assertNotEqual(runner._proc.pid, old_pid)
            finally:
                runner.shutdown()


if __name__ == "__main__":
    unittest.main()
