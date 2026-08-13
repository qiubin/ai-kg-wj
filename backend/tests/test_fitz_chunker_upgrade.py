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
from app.parsing.base import BLOCK_HEADING, BLOCK_TEXT
from app.parsing.fitz_engine import FitzEngine, FitzUnsuitableError
from app.parsing.router import ParseRouter
from app.services.chunk_service import (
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
        blocks = [{"type": "text", "text": "正文内容。", "page_no": 1}]
        drafts = self.chunker.build_chunks({"blocks": blocks}, doc_title="指南")
        self.assertEqual(drafts[0].metadata["chunker_version"], 4)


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
