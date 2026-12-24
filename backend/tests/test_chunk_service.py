"""Tests for the v2 chunker: noise normalization, running header/footer
filtering, inline heading repair and semantic block merging."""

import unittest

from app.core.config import Settings
from app.services.chunk_service import (
    CHUNKER_VERSION,
    ChunkService,
    heading_key,
    is_heading_line,
    is_noise,
    normalize_noise,
)


def make_settings(chunk_size: int = 900, chunk_overlap: int = 120) -> Settings:
    return Settings(chunk_size=chunk_size, chunk_overlap=chunk_overlap)


def block(index: int, block_type: str, text: str, page_no: int = 1, section_title: str = ""):
    return {
        "id": f"block_{index}",
        "type": block_type,
        "page_no": page_no,
        "section_title": section_title,
        "text": text,
    }


class NormalizeNoiseTest(unittest.TestCase):
    def test_merges_spaced_digits(self):
        self.assertEqual(normalize_noise("2 0 2 4 年"), "2024 年")
        self.assertEqual(normalize_noise("1 2 4 9 7 名"), "12497 名")

    def test_merges_spaced_decimals(self):
        self.assertEqual(normalize_noise("1 . 2 4 倍"), "1.24 倍")
        self.assertEqual(normalize_noise("3 0 . 0 g"), "30.0 g")

    def test_merges_cjk_spacing(self):
        self.assertEqual(normalize_noise("《 中国 吸烟 报告 》"), "《中国吸烟报告》")

    def test_keeps_latin_words(self):
        self.assertEqual(normalize_noise("ONNX Runtime 引擎"), "ONNX Runtime 引擎")

    def test_is_noise(self):
        self.assertTrue(is_noise("/"))
        self.assertTrue(is_noise("证"))
        self.assertTrue(is_noise("、，。"))
        self.assertFalse(is_noise("Ⅱa"))
        self.assertFalse(is_noise("高血压"))


    def test_merges_digits_across_line_breaks(self):
        # Wrapped numbers ("8\n0", "2\n0\n3\n0") are merged back into one
        # run so the sliding window never cuts inside them.
        self.assertEqual(
            normalize_noise("每年有超过8\n0多万人"), "每年有超过80多万人"
        )
        self.assertEqual(normalize_noise("预计到2\n0\n3\n0年"), "预计到2030年")
        # Paragraph breaks are never digit-adjacent, so they stay.
        self.assertEqual(normalize_noise("第1章\n\n2节"), "第1章\n\n2节")


class HeadingDetectionTest(unittest.TestCase):
    def test_heading_line_patterns(self):
        self.assertTrue(is_heading_line("1.3.5 过量饮酒"))
        self.assertTrue(is_heading_line("第三章 诊断"))
        self.assertTrue(is_heading_line("## 概述"))
        self.assertFalse(is_heading_line("男性饮酒频率 ≤2 次/周"))
        self.assertFalse(is_heading_line("x" * 120))

    def test_heading_key_ignores_whitespace(self):
        self.assertEqual(heading_key("1.3.5 过量饮酒"), heading_key("1 . 3 . 5  过量饮酒"))


class ChunkMergeTest(unittest.TestCase):
    def setUp(self):
        self.chunker = ChunkService(make_settings())

    def test_merges_small_blocks_of_same_section(self):
        parsed = {
            "blocks": [
                block(1, "heading", "1 总论"),
                block(2, "text", "高血压是常见的心血管疾病。", section_title="1 总论"),
                block(3, "text", "我国患病率持续升高。", section_title="1 总论"),
                block(4, "heading", "2 诊断", page_no=2),
                block(5, "text", "诊断标准依据诊室血压测量结果确定。", page_no=2, section_title="2 诊断"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        text_chunks = [c for c in chunks if c.content_type == "text"]
        self.assertEqual(len(text_chunks), 2)
        first = text_chunks[0]
        self.assertIn("高血压是常见的心血管疾病。", first.content)
        self.assertIn("我国患病率持续升高。", first.content)
        self.assertEqual(first.section_title, "1 总论")
        self.assertEqual(text_chunks[1].section_title, "2 诊断")

    def test_table_is_a_merge_boundary_and_own_chunk(self):
        parsed = {
            "blocks": [
                block(1, "text", "血压分类见下表，具体数值如下表所示。"),
                {"id": "b2", "type": "table", "page_no": 1, "section_title": "",
                 "table": [["分类", "收缩压"], ["正常", "120"]]},
                block(3, "text", "表格下方继续说明诊断的具体流程细节。"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        types = [c.content_type for c in chunks]
        self.assertEqual(types, ["text", "table", "text"])
        self.assertTrue(chunks[1].content.startswith("[TABLE]"))

    def test_table_chunk_carries_caption_and_footnote(self):
        parsed = {
            "blocks": [
                {"id": "b1", "type": "table", "page_no": 2, "section_title": "",
                 "text": "表3 全国高血压患病率调查",
                 "table": [["研究名称", "患病率(%)"], ["全国高血压抽样调查", "13.6"]],
                 "metadata": {"content_type": "table", "table_footnote": "注:a为患病粗率。"}},
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        self.assertEqual(len(chunks), 1)
        content = chunks[0].content
        self.assertTrue(content.startswith("[TABLE] 表3 全国高血压患病率调查"))
        self.assertIn("注:a为患病粗率。", content)
        self.assertEqual(chunks[0].metadata["table_caption"], "表3 全国高血压患病率调查")

    def test_table_cells_with_commas_keep_column_positions(self):
        # 单元格里的半角逗号（"5~100 μg/min ,IV"）若用 ", " 分隔会多切一列。
        parsed = {
            "blocks": [
                {"id": "b1", "type": "table", "page_no": 1, "section_title": "",
                 "text": "表33 高血压急症常用注射用降压药",
                 "table": [["降压药", "剂量"], ["硝酸甘油", "5~100 μg/min ,IV"]],
                 "metadata": {"content_type": "table"}},
            ]
        }
        content = self.chunker.build_chunks(parsed, "指南")[0].content
        rows = content.splitlines()[1:]
        self.assertEqual(len(rows), 2)
        self.assertEqual([len(row.split("\t")) for row in rows], [2, 2])
        self.assertEqual(rows[1].split("\t"), ["硝酸甘油", "5~100 μg/min ,IV"])

    def test_noise_blocks_are_dropped(self):
        parsed = {
            "blocks": [
                block(1, "text", "这是有效的正文内容，长度足够进入分块结果。"),
                block(2, "text", "/"),
                block(3, "text", "证"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        self.assertEqual(len(chunks), 1)
        self.assertNotIn("证", chunks[0].content)

    def test_repeated_body_blocks_preserved(self):
        blocks = [
            block(1, "text", "剂量10mg", 1),
            block(2, "text", "剂量20mg", 2),
            block(3, "text", "其他正文内容", 3),
        ]
        self.assertEqual(self.chunker._drop_running_headers(blocks), blocks)
        repeated = [block(i, "text", "这是跨页重复但仍有意义的正文。", i) for i in range(1, 4)]
        self.assertEqual(self.chunker._drop_running_headers(repeated), repeated)

    def test_unlabeled_repeated_header_is_preserved(self):
        header = "中国高血压防治指南页眉文字"
        blocks = []
        for page in range(1, 6):
            blocks.append(block(2 * page, "text", header, page))
            blocks.append(block(2 * page + 1, "text", f"这是第{page}页的正文内容，长度必须足够才能成功分块。", page))
        self.assertEqual(self.chunker._drop_running_headers(blocks), blocks)
        chunks = self.chunker.build_chunks({"blocks": blocks}, "指南")
        self.assertEqual(" ".join(c.content for c in chunks).count(header), 5)

    def test_doi_banner_does_not_start_reference_filtering(self):
        banner = "Annual review (Journal of Medicine, 2026, doi: 10.1234/jmed.123)"
        bodies = [f"Section {name} contains essential information for the reader."
                  for name in ("One", "Two", "Three", "Four", "Five", "Six")]
        blocks = []
        for page, body in enumerate(bodies, 1):
            blocks.append(block(2 * page, "text", banner, page))
            blocks.append(block(2 * page + 1, "text", body, page))
        chunks = self.chunker.build_chunks({"blocks": blocks}, "Guide")
        content = " ".join(c.content for c in chunks)
        self.assertNotIn("Journal of Medicine", content)
        for body in bodies:
            self.assertIn(body, content)

    def test_only_matching_page_edges_are_removed(self):
        blocks = []
        expected = []
        for page in range(1, 5):
            banner = f"·{page}·指南内部资料"
            body = [
                block(4 * page, "text", f"第一段剂量{page}mg", page),
                block(4 * page + 1, "text", banner, page),
                block(4 * page + 2, "text", f"第二段剂量{page}mg", page),
            ]
            footer = block(100 + page, "text", f"文献汇编·{page}·", page)
            blocks.extend([block(4 * page - 1, "text", banner, page), *body, footer])
            expected.extend(body)
        self.assertEqual(self.chunker._drop_running_headers(blocks), expected)

    def test_numeric_body_survives_chunking(self):
        body = "本段治疗方案规定剂量{}mg，每日一次，疗程和随访按原文执行。"
        blocks = []
        for page in range(1, 4):
            blocks.append(block(2 * page, "text", f"·{page}·" + body.format(page * 10), page))
            blocks.append(block(2 * page + 1, "text", "每页都需要保留的说明文字。", page))
        chunks = self.chunker.build_chunks({"blocks": blocks}, "测试")
        content = " ".join(c.content for c in chunks)
        self.assertIn("10mg", content)
        self.assertIn("20mg", content)
        self.assertIn("30mg", content)

    def test_inline_heading_reanchors_section(self):
        parsed = {
            "blocks": [
                block(1, "heading", "1.1 流行趋势"),
                block(2, "text", "1 . 3 . 5 过量饮酒\n长期过量饮酒会严重影响健康。",
                      section_title="1.1 流行趋势"),
                block(3, "text", "男性饮酒者发生高血压的风险是不饮酒者的1.24倍。",
                      section_title="1.1 流行趋势"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        sections = [c.section_title for c in chunks]
        self.assertIn("1.1 流行趋势", sections)
        self.assertIn("1.3.5 过量饮酒", sections)
        drinking = [c for c in chunks if c.section_title == "1.3.5 过量饮酒"]
        self.assertTrue(any("长期过量饮酒" in c.content for c in drinking))

    def test_digit_noise_normalized_in_content(self):
        parsed = {
            "blocks": [
                block(1, "text", "根据报告，2 0 2 0 年我国饮酒人数众多，风险为 1 . 2 4 倍。"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        self.assertIn("2020", chunks[0].content)
        self.assertIn("1.24", chunks[0].content)
        self.assertNotIn("2 0 2 0", chunks[0].content)

    def test_oversized_buffer_slides(self):
        small = ChunkService(make_settings(chunk_size=100, chunk_overlap=10))
        parsed = {"blocks": [block(1, "text", "高" * 350)]}
        chunks = small.build_chunks(parsed, "指南")
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(len(c.content) <= 110 for c in chunks))

    def test_confirmed_headings_filter(self):
        confirmed = {"1总论": "1 总论"}  # heading_key("1 总论")
        parsed = {
            "blocks": [
                block(1, "heading", "· 指 南 ·"),  # rejected -> content
                block(2, "heading", "1 总论"),
                block(3, "text", "正文内容必须足够长以便通过最小长度过滤检查。", section_title="1 总论"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南", confirmed_headings=confirmed)
        sections = {c.section_title for c in chunks}
        self.assertIn("1 总论", sections)
        # The rejected banner is demoted to content, never a section.
        self.assertNotIn("· 指 南 ·", sections)
        self.assertTrue(any("指南" in c.content for c in chunks))

    def test_confirmed_headings_gate_inline_detection(self):
        confirmed = {"1.3.5过量饮酒": "1.3.5 过量饮酒"}
        parsed = {
            "blocks": [
                block(1, "text", "1.3.5 过量饮酒\n长期过量饮酒会严重影响身体健康。"),
                block(2, "text", "2 诊断\n这一行开头形似标题但未被确认，应作为正文合并。"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南", confirmed_headings=confirmed)
        sections = [c.section_title for c in chunks]
        self.assertIn("1.3.5 过量饮酒", sections)
        # "2 诊断" is not confirmed: no new section boundary for it.
        self.assertNotIn("2 诊断", sections)

    def test_garbage_headings_demoted_deterministically(self):
        # Layout models mislabel table cells ("7.7") and banners as headings;
        # the deterministic path must demote them to content.
        parsed = {
            "blocks": [
                block(1, "heading", "1 总论"),
                block(2, "text", "高血压患病率随年龄增长持续升高的趋势说明。"),
                block(3, "heading", "7.7"),
                block(4, "text", "老年人群的收缩压平均值明显高于中青年人群。"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南")
        sections = {c.section_title for c in chunks}
        self.assertEqual(sections, {"1 总论"})
        self.assertTrue(any("7.7" in c.content for c in chunks))

    def test_confirmed_prefix_splits_fused_heading(self):
        # The layout model fuses a heading with the paragraph that follows
        # ("1.3.3 增龄增龄是..."); a confirmed heading prefix anchors a split.
        confirmed = {"1.3.3增龄": "1.3.3 增龄"}
        parsed = {
            "blocks": [
                block(1, "text", "1.3.3 增龄增龄是导致高血压的重要因素，需要关注。"),
            ]
        }
        chunks = self.chunker.build_chunks(parsed, "指南", confirmed_headings=confirmed)
        target = [c for c in chunks if c.section_title == "1.3.3 增龄"]
        self.assertEqual(len(target), 1)
        self.assertIn("增龄是导致高血压的重要因素", target[0].content)

    def test_chunker_version_in_metadata(self):
        parsed = {"blocks": [block(1, "text", "正文内容必须足够长以便通过最小长度过滤检查。")]}
        chunks = self.chunker.build_chunks(parsed, "指南")
        self.assertEqual(chunks[0].metadata.get("chunker_version"), CHUNKER_VERSION)


if __name__ == "__main__":
    unittest.main()
