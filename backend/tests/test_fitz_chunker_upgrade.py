"""Tests for the L1 upgrades: FitzEngine fast path + ChunkService V3.

Covers:
- FitzEngine: text-layer extraction, font-size heading detection,
  two-column fallback signal.
- ParseRouter: text-layer probe routing (fast path vs scanned).
- ChunkService V3: inline heading scan across all lines, list-item guard,
  reference-chapter cut-off, decorative-block filtering, numeric
  non-headings, sentence-boundary sliding window.
"""

import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.parsing.base import BLOCK_HEADING, BLOCK_TABLE, BLOCK_TEXT, ParseBlock, ParseResult
from app.parsing.fitz_engine import FitzEngine, FitzUnsuitableError
from app.parsing.router import ParseRouter
from app.services.chunk_service import (
    CHUNKER_VERSION,
    ChunkDraft,
    ChunkService,
    is_heading_line,
)


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


def build_text_pdf(path: Path, pages: int = 2) -> None:
    """A simple single-column text PDF with a large-font heading."""
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "第一章 我国人群高血压流行及防控现状", fontsize=16, fontname="china-s")
    page.insert_text((72, 110), "遗传因素和生活方式均影响高血压的发病风险。", fontsize=12, fontname="china-s")
    page.insert_text((72, 140), "1.3.5 过量饮酒", fontsize=12, fontname="china-s")
    page.insert_text((72, 170), "长期过量饮酒或偶尔大量饮酒均会严重影响健康。", fontsize=12, fontname="china-s")
    for index in range(1, pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"第 {index + 1} 页正文内容示例，包含足够长度的文本内容。", fontsize=12, fontname="china-s")
        page.insert_text((72, 110), "继续补充本页的正文段落，保证每页都有充足文本层。", fontsize=12, fontname="china-s")
    doc.save(str(path))


def build_two_column_pdf(path: Path) -> None:
    """Six blocks across two columns spanning most of the page height."""
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for row, y in enumerate((100, 300, 600), start=1):
        page.insert_text((72, y), f"左栏第{row}行内容示例", fontsize=12, fontname="china-s")
        page.insert_text((380, y), f"右栏第{row}行内容示例", fontsize=12, fontname="china-s")
    doc.save(str(path))


def build_blank_pdf(path: Path, pages: int = 2) -> None:
    import fitz

    doc = fitz.open()
    for _ in range(pages):
        doc.new_page(width=595, height=842)
    doc.save(str(path))


class FitzEngineTest(unittest.TestCase):
    def test_extracts_text_and_marks_large_font_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            result = FitzEngine(path).parse()

            self.assertEqual(result.metadata["parser"], "fitz-text")
            self.assertEqual(result.metadata["processed_page_count"], 2)
            self.assertEqual(result.metadata["failed_pages"], [])
            headings = [b for b in result.blocks if b.type == BLOCK_HEADING]
            self.assertTrue(
                any("第一章" in h.text for h in headings),
                [h.text for h in headings],
            )
            all_text = result.text
            self.assertIn("过量饮酒", all_text)
            self.assertIn("长期过量饮酒", all_text)

    def test_two_column_raises_unsuitable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "two_col.pdf"
            build_two_column_pdf(path)
            with self.assertRaises(FitzUnsuitableError):
                FitzEngine(path).parse()

    def test_inline_numbered_heading_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            result = FitzEngine(path).parse()
            # The text layer keeps the inline numbered heading; section
            # re-anchoring of mid-block headings is ChunkService's job
            # (covered by test_inline_heading_anywhere_in_block_reanchors_section).
            texts = [b.text for b in result.blocks]
            self.assertTrue(any("1.3.5 过量饮酒" in t for t in texts))
            self.assertTrue(any("长期过量饮酒" in t for t in texts))


class RouterPageReplacementTest(unittest.TestCase):
    """Table-dense pages are re-parsed with Docling and SUBSTITUTE the fitz
    blocks. Filtering the merged list by page number (instead of the base
    blocks) deleted the replacements too and left those pages empty."""

    def _fake_docling(self, factory):
        class FakeDocling:
            name = "docling"

            def __init__(self, file_path, mime_type=None, ocr=False, timeout_seconds=300, batch_pages=24):
                self.file_path = Path(file_path)
                self.ocr = ocr

            def parse(self):
                return factory(self.file_path)

            @staticmethod
            def _blocks_to_markdown(blocks):
                return "\n\n".join(b.text for b in blocks if b.text)

            @staticmethod
            def _blocks_to_text(blocks):
                return "\n\n".join(b.text for b in blocks if b.text)

            @staticmethod
            def _build_pages(blocks, source_page_count=None):
                return [{"page_no": b.page_no, "text": b.text, "tables": []} for b in blocks]

        return FakeDocling

    def test_replaced_page_keeps_docling_blocks(self):
        import app.parsing.router as router_module

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            settings = make_settings(Path(tmp))
            router = ParseRouter(settings)

            base = ParseResult(
                title="guide",
                blocks=[
                    ParseBlock(type=BLOCK_TEXT, text="第一页正文。", page_no=1, order=1),
                    ParseBlock(type=BLOCK_TEXT, text="乱码的表格行 1 2 3", page_no=2, order=2),
                ],
                file_name="guide.pdf",
                parser_name="fitz-text",
                text="第一页正文。\n乱码的表格行 1 2 3",
                pages=[],
                metadata={"source_page_count": 2, "processed_page_count": 2, "failed_pages": []},
            )

            def build_retry(subset_path: Path) -> ParseResult:
                # Docling on the extracted single-page PDF: page 1 of the
                # subset maps back to original page 2.
                return ParseResult(
                    title="subset",
                    blocks=[
                        ParseBlock(
                            type=BLOCK_TABLE,
                            text="| 药物 | 剂量 |\n| CCB | 5mg |",
                            table=[["药物", "剂量"], ["CCB", "5mg"]],
                            page_no=1,
                            order=1,
                        ),
                    ],
                    file_name=subset_path.name,
                    parser_name="docling",
                    text="| 药物 | 剂量 |\n| CCB | 5mg |",
                    pages=[],
                    metadata={},
                )

            original = router_module.DoclingEngine
            router_module.DoclingEngine = self._fake_docling(build_retry)
            try:
                outcome = router._retry_pages_with_docling(
                    path, "application/pdf", base, [2], ocr=False, replace=True
                )
            finally:
                router_module.DoclingEngine = original

            self.assertIsNotNone(outcome)
            merged, quality = outcome
            pages = {}
            for block in merged.blocks:
                pages.setdefault(block.page_no, []).append(block)

            self.assertEqual([b.text for b in pages[1]], ["第一页正文。"])
            self.assertIsNotNone(pages.get(2), "替换页不能为空（回归：曾被整体删除）")
            self.assertEqual(len(pages[2]), 1)
            self.assertEqual(pages[2][0].type, BLOCK_TABLE)
            self.assertIn("CCB", merged.text)
            self.assertNotIn("乱码的表格行", merged.text)

    def test_merge_mode_keeps_base_blocks(self):
        import app.parsing.router as router_module

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            router = ParseRouter(make_settings(Path(tmp)))
            base = ParseResult(
                title="guide",
                blocks=[ParseBlock(type=BLOCK_TEXT, text="第一页正文。", page_no=1, order=1)],
                file_name="guide.pdf",
                parser_name="fitz-text",
                text="第一页正文。",
                pages=[],
                metadata={"source_page_count": 2, "processed_page_count": 1, "failed_pages": [2]},
            )

            def build_retry(subset_path: Path) -> ParseResult:
                return ParseResult(
                    title="subset",
                    blocks=[ParseBlock(type=BLOCK_TEXT, text="OCR 补回的第二页。", page_no=1, order=1)],
                    file_name=subset_path.name,
                    parser_name="docling",
                    text="OCR 补回的第二页。",
                    pages=[],
                    metadata={},
                )

            original = router_module.DoclingEngine
            router_module.DoclingEngine = self._fake_docling(build_retry)
            try:
                outcome = router._retry_pages_with_docling(
                    path, "application/pdf", base, [2], ocr=True
                )
            finally:
                router_module.DoclingEngine = original

            self.assertIsNotNone(outcome)
            merged, quality = outcome
            texts = [b.text for b in merged.blocks]
            self.assertIn("第一页正文。", texts)  # merge 语义：base 块保留
            self.assertIn("OCR 补回的第二页。", texts)
            self.assertEqual(merged.metadata["failed_pages"], [])
            self.assertEqual(merged.metadata["processed_page_count"], 2)
            self.assertEqual(quality["coverage_ratio"], 1.0)


class FitzHeadingGuardTest(unittest.TestCase):
    """Fragments from tables/figures/references must not become headings."""

    def test_junk_fragments_are_not_headings(self):
        import fitz

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "frag.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 72), "1.3.5 过量饮酒", fontsize=15, fontname="china-s")
            body_y = 110
            for frag in ("75523.2b(27.9a)", "2045.1a", "mmHg", "15%", "tissue", "vera,", "719.e8."):
                page.insert_text((72, body_y), frag, fontsize=15, fontname="helv")
                body_y += 24
            page.insert_text((72, body_y), "长期过量饮酒或偶尔大量饮酒均会严重影响健康。", fontsize=10, fontname="china-s")
            doc.save(str(path))

            result = FitzEngine(path).parse()
            headings = [b.text for b in result.blocks if b.type == BLOCK_HEADING]
            joined = "\n".join(b.text for b in result.blocks if b.type == BLOCK_TEXT)

            self.assertIn("1.3.5 过量饮酒", headings)
            for frag in ("75523.2b(27.9a)", "2045.1a", "mmHg", "15%", "tissue", "vera,", "719.e8."):
                self.assertNotIn(frag, headings, f"{frag} 被误判为标题")
                # 段落合并后碎片不再逐块独立存在，但内容不得丢失。
                self.assertIn(frag, joined, f"{frag} 不应丢失")

    def test_english_numbered_heading_is_kept(self):
        self.assertTrue(FitzEngine._is_numbered_heading("9.Pharmacologic treatment"))
        self.assertTrue(FitzEngine._is_numbered_heading("1.3.10其他危险因素"))
        self.assertFalse(FitzEngine._is_numbered_heading("75523.2b(27.9a)"))
        self.assertFalse(FitzEngine._is_numbered_heading("2045.1a"))
        self.assertFalse(FitzEngine._is_numbered_heading("719.e8."))
        self.assertFalse(FitzEngine._is_numbered_heading("0多万人因烟草失去生命"))


class RouterPdfRoutingTest(unittest.TestCase):
    def test_text_layer_pdf_routes_to_fitz(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            # Test PDFs are sparse; lower the text-layer threshold.
            settings.parser_text_layer_min_chars_per_page = 40
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            probe = ParseRouter(settings)._probe_text_layer(path)
            self.assertTrue(probe["is_text_layer"])
            self.assertFalse(probe["is_scanned"])
            parsed = ParseRouter(settings).parse(path)
            self.assertEqual(parsed["metadata"]["parser"], "fitz-text")

    def test_blank_pdf_probes_as_scanned(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            path = Path(tmp) / "scan.pdf"
            build_blank_pdf(path)
            probe = ParseRouter(settings)._probe_text_layer(path)
            self.assertTrue(probe["is_scanned"])
            self.assertFalse(probe["is_text_layer"])

    def test_text_first_off_keeps_docling_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            settings.parser_pdf_text_first = False
            settings.parser_text_layer_min_chars_per_page = 40
            path = Path(tmp) / "guide.pdf"
            build_text_pdf(path)
            probe = ParseRouter(settings)._probe_text_layer(path)
            self.assertTrue(probe["is_text_layer"])  # probe unaffected
            parsed = ParseRouter(settings).parse(path)
            self.assertEqual(parsed["metadata"]["parser"], "docling")


class RunningHeaderTest(unittest.TestCase):
    def setUp(self):
        self.chunker = ChunkService(Settings())

    def test_repeated_head_with_varying_page_numbers_is_dropped(self):
        """跑马页眉每页只有页码不同，精确匹配去重因此失效。"""
        bodies = [
            "高血压的流行病学数据来自全国抽样调查。",
            "降压治疗的目标值需结合患者耐受性。",
            "生活方式的干预应贯穿治疗全程。",
            "联合用药可提高血压达标率。",
            "靶器官损害的评估决定危险分层。",
            "继发性高血压的筛查不可遗漏。",
            "家庭血压监测有助于识别白大衣高血压。",
            "老年患者的降压速度应平缓。",
            "妊娠期高血压用药需谨慎选择。",
            "随访频率依据血压控制情况调整。",
        ]
        blocks = []
        for page, body in enumerate(bodies, start=1):
            marker = f"·{600 + page}·"
            head = f"{marker}高血压指南 内部资料 第三版" if page % 2 else f"高血压指南 内部资料 第三版{marker}"
            blocks.append({"type": "text", "text": head, "page_no": page})
            blocks.append({"type": "text", "text": body, "page_no": page})
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertNotIn("内部资料第三版", "".join(contents.split()))
        self.assertIn("联合用药可提高血压达标率", contents)

    def test_journal_running_head_variants_are_decorative(self):
        # 《中华高血压杂志(中英文)》的两种页眉版式（页码在前/在后）
        self.assertTrue(
            ChunkService._is_decorative_block("·604·中华高血压杂志(中英文)2024年7月第32卷第7期 Chin")
        )
        self.assertTrue(
            ChunkService._is_decorative_block("中华高血压杂志(中英文)2024年7月第32卷第7期 Chin·603·")
        )
        self.assertTrue(ChunkService._is_decorative_block("·603·"))
        # 正文里提到期刊名不应被误删
        self.assertFalse(
            ChunkService._is_decorative_block("本指南发表于中华高血压杂志(中英文)2024年7月第32卷第7期，\n作者为修订委员会。")
        )


class ChunkServiceV3Test(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.chunker = ChunkService(self.settings)

    def test_inline_heading_anywhere_in_block_reanchors_section(self):
        blocks = [
            {"type": "heading", "text": "1.1 我国人群高血压患病率", "page_no": 1},
            {"type": "text", "text": "遗传因素是导致高血压的重要危险因素。", "page_no": 1},
            {"type": "text", "text": "1.3.5 过量饮酒\n长期过量饮酒或偶尔大量饮酒均会严重影响健康。", "page_no": 2},
            {"type": "text", "text": "我国饮酒人数众多，日均酒精摄入量较高。", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        sections = [d.section_title for d in drafts if d.content_type == "text"]
        self.assertIn("1.3.5 过量饮酒", sections)
        # The paragraph after the inline heading belongs to it.
        drinking = [
            d for d in drafts if "日均酒精摄入量" in d.content
        ]
        self.assertTrue(drinking)
        self.assertEqual(drinking[0].section_title, "1.3.5 过量饮酒")

    def test_consecutive_numbered_lines_stay_list_not_headings(self):
        blocks = [
            {"type": "heading", "text": "1 生活方式干预", "page_no": 1},
            {"type": "text", "text": "1. 减少钠盐摄入\n2. 增加钾盐摄入\n3. 合理膳食", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        sections = [d.section_title for d in drafts if d.content_type == "text"]
        self.assertNotIn("1. 减少钠盐摄入", sections)
        self.assertNotIn("2. 增加钾盐摄入", sections)
        self.assertNotIn("3. 合理膳食", sections)

    def test_reference_chapter_is_cut_off(self):
        blocks = [
            {"type": "heading", "text": "1 我国人群高血压流行及防控现状", "page_no": 1},
            {"type": "text", "text": "正文内容示例。", "page_no": 1},
            {"type": "heading", "text": "参考文献", "page_no": 8},
            {"type": "text", "text": "[1] 王文. 中国高血压防治指南. 2024.", "page_no": 9},
            {"type": "text", "text": "[2] 张维忠. 高血压诊断标准. 2020.", "page_no": 10},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertIn("正文内容示例", contents)
        self.assertNotIn("[1]", contents)
        self.assertNotIn("[2]", contents)

    def test_reference_heading_early_in_doc_keeps_content(self):
        # Guard: reference heading before 40% of the document is not cut.
        blocks = [
            {"type": "heading", "text": "参考文献", "page_no": 1},
            {"type": "text", "text": "[1] 某文献", "page_no": 1},
            {"type": "text", "text": "正文内容示例。", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertIn("正文内容示例", contents)

    def test_reference_title_inside_text_block_still_cuts(self):
        # "参考文献" has no numbering prefix, so it is not a heading line;
        # it must still trigger the cut when it appears as a block line.
        blocks = [
            {"type": "heading", "text": "1 我国人群高血压流行及防控现状", "page_no": 1},
            {"type": "text", "text": "正文内容示例。", "page_no": 2},
            {"type": "text", "text": "中华高血压杂志 2024 年 7 月第 32 卷\n参考文献\n[1] 梅, 静. 中国高血压防治指南. 2024.", "page_no": 60},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertIn("正文内容示例", contents)
        self.assertNotIn("[1]", contents)

    def test_committee_heading_cuts_author_list(self):
        blocks = [
            {"type": "heading", "text": "1 我国人群高血压流行及防控现状", "page_no": 1},
            {"type": "text", "text": "正文内容示例。", "page_no": 2},
            {"type": "heading", "text": "中国高血压防治指南(2024年修订版)修订委员会", "page_no": 90},
            {"type": "text", "text": "主任委员：王文\n副主任委员：张维忠\n委员：李南方", "page_no": 91},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertIn("正文内容示例", contents)
        self.assertNotIn("主任委员", contents)
        self.assertNotIn("张维忠", contents)

    def test_body_committee_mention_is_kept(self):
        # "国家卫生健康委员会" inside body text must not trigger a cut.
        blocks = [
            {"type": "heading", "text": "1 我国人群高血压流行及防控现状", "page_no": 1},
            {"type": "text", "text": "国家卫生健康委员会发布的相关政策对高血压防治有指导意义。", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertIn("国家卫生健康委员会", contents)

    def test_decorative_blocks_are_dropped(self):
        blocks = [
            {"type": "text", "text": "中国循环杂志 2024 年 10 月 第 39 卷 第 10 期（总第 316 期）", "page_no": 1},
            {"type": "text", "text": "944", "page_no": 1},
            {"type": "text", "text": "这是正文内容，包含 2024 年 10 月的信息。", "page_no": 1},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        contents = "".join(d.content for d in drafts)
        self.assertNotIn("中国循环杂志", contents)
        self.assertNotIn("总第 316 期", contents)
        self.assertNotIn("\n944\n", contents)
        self.assertIn("这是正文内容", contents)

    def test_bare_numbers_are_not_headings(self):
        for sample in ["0.8", "5.1", "12.5", "1.3.5"]:
            self.assertFalse(is_heading_line(sample), sample)
        self.assertTrue(is_heading_line("1.3.5 过量饮酒"))
        self.assertTrue(is_heading_line("第三章 诊断"))
        # Sentence-ending lines are list items, not headings.
        self.assertFalse(is_heading_line("1. 减少钠盐摄入。"))

    def test_sliding_window_cuts_at_sentence_boundary(self):
        text = "字" * 50 + "。" + "字" * 50 + "。" + "字" * 50
        pieces = ChunkService._sliding_window(text, 100, 20)
        self.assertEqual(pieces[0], "字" * 50 + "。")
        # Every non-final piece ends on the sentence boundary (no mid-sentence
        # hard cut); window overlap may repeat content between pieces, so
        # only the boundary property is asserted.
        for piece in pieces[:-1]:
            self.assertTrue(piece.endswith("。"), repr(piece[-5:]))

    def test_sliding_window_hard_cut_only_without_boundary(self):
        text = "无标点长文本" * 200
        pieces = ChunkService._sliding_window(text, 900, 120)
        self.assertGreater(len(pieces), 1)
        self.assertEqual(len(pieces[0]), 900)

    def test_fused_heading_line_splits_heading_from_paragraph(self):
        # Layout output often fuses "1.3.5 过量饮酒" with its first
        # paragraph into one line ending with a sentence stop.
        blocks = [
            {"type": "heading", "text": "1.1 我国人群高血压患病率", "page_no": 1},
            {"type": "text", "text": "1.3.5 过量饮酒 长期过量饮酒或偶尔大量饮酒均会严重影响健康。", "page_no": 2},
            {"type": "text", "text": "对 12497 名成人随访 5 年发现风险升高。", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        sections = [d.section_title for d in drafts if d.content_type == "text"]
        self.assertIn("1.3.5 过量饮酒", sections)
        drinking = [d for d in drafts if "12497" in d.content]
        self.assertTrue(drinking)
        self.assertEqual(drinking[0].section_title, "1.3.5 过量饮酒")

    def test_fused_heading_does_not_split_plain_sentences(self):
        blocks = [
            {"type": "heading", "text": "1 生活方式干预", "page_no": 1},
            {"type": "text", "text": "每日食盐摄入量应低于 5 克以控制血压水平。", "page_no": 2},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        sections = [d.section_title for d in drafts if d.content_type == "text"]
        self.assertEqual(sections, ["1 生活方式干预"])

    def test_chunker_version_in_metadata(self):
        # 必须写入当前版本号：document_service 靠它判断切片是否过期而重切。
        blocks = [{"type": "text", "text": "正文内容。", "page_no": 1}]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        self.assertEqual(drafts[0].metadata["chunker_version"], CHUNKER_VERSION)


    def test_text_layer_fragments_are_not_headings(self):
        for sample in [
            "0多万人因烟草失去生命,10预计到2030年将增至每",
            "0万人。年20",
            "8岁以上人群高血压的知晓率、1治疗率和控制率分别",
        ]:
            self.assertFalse(is_heading_line(sample), sample)
        # Real numbered headings keep working, including no-space multi-dot
        # labels ("1.3.5过量饮酒") seen in guideline text layers.
        self.assertTrue(is_heading_line("1.3.5 过量饮酒"))
        self.assertTrue(is_heading_line("1.3.5过量饮酒"))
        self.assertTrue(is_heading_line("1 生活方式干预"))
        self.assertTrue(is_heading_line("第三章 诊断"))

    def test_fragment_headings_are_demoted_to_content(self):
        blocks = [
            {"type": "heading", "text": "1 生活方式干预", "page_no": 3},
            {"type": "heading", "text": "0多万人因烟草失去生命,10预计到2030年将增至每", "page_no": 3},
            {"type": "text", "text": "每年有超过100多万人因烟草失去生命,预计到2030年将增至每年200万人。", "page_no": 3},
        ]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="报告")
        sections = {d.section_title for d in drafts}
        self.assertIn("1 生活方式干预", sections)
        self.assertNotIn("0多万人因烟草失去生命,10预计到2030年将增至每", sections)
        contents = "".join(d.content for d in drafts)
        self.assertIn("0多万人因烟草失去生命,10预计到2030年将增至每", contents)

    def test_small_fragments_merge_into_neighbor(self):
        frag = ChunkDraft(
            content="0万人。年20", page_no=3, section_title="1 总论"
        )
        main = ChunkDraft(
            content="我国每年有超过100多万人因烟草失去生命,预计到2030年将增至每年200万人。",
            page_no=3,
            section_title="1 总论",
        )
        merged = self.chunker._merge_small_fragments([main, frag])
        self.assertEqual(len(merged), 1)
        self.assertIn("0万人。年20", merged[0].content)

    def test_sliding_window_avoids_mid_number_cuts(self):
        # The only candidate boundary is the dot inside "1.24"; cutting there
        # would split the number, so the window hard-cuts past it instead.
        text = "字" * 60 + "1.24" + "字" * 120
        pieces = ChunkService._sliding_window(text, 100, 20)
        self.assertIn("1.24", pieces[0])

    def test_sliding_window_prefers_clause_over_line_break(self):
        # "将增至每\n年200万人" wraps mid-word; the window must skip the
        # line break and cut at the later clause boundary (，) instead.
        text = "字" * 50 + "预计到2030年将增至每\n年200万人,这个数字仍在增长" + "字" * 200
        pieces = ChunkService._sliding_window(text, 100, 20)
        self.assertIn("每\n年200万人", pieces[0])

if __name__ == "__main__":
    unittest.main()
