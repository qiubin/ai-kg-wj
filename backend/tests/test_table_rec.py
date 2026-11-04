"""Table structure recovery tests: gating, regions, matrix mapping.

No model downloads: the LORE/RapidOCR stack is exercised only through the
recognizer availability guard; matrix paths run against synthetic pages
built with PyMuPDF so the geometric heuristics (caption bands, hline
groups, paragraph merge inputs) are tested deterministically.
"""

from __future__ import annotations

import unittest

from app.parsing.base import BLOCK_TABLE, BLOCK_TEXT, ParseBlock
from app.parsing.table_rec import (
    gate_matrix,
    html_to_matrix,
)


class GateMatrixTest(unittest.TestCase):
    def test_rejects_single_row_or_column(self):
        self.assertFalse(gate_matrix([["a", "b"]]))
        self.assertFalse(gate_matrix([["a"], ["b"]]))

    def test_rejects_prose_layout_with_duplicated_columns(self):
        # LORE 把双栏正文当表：整句进单元格，且同一行两列内容重复。
        matrix = [
            ["", "究进展，对心血管风险分层内容进行部分修改(表8、"],
            ["表9)。影响高血压患者心血管预后的危险因素中增", ""],
            ["加了心率增快和高尿酸血症[128-129]。靶器官损害中增", "加了心率增快和高尿酸血症[128-129]。靶器官损害中增"],
            ["加了 baPWV[120-121]，cfPWV由≥12 m/s改为≥", ""],
            ["10 m/s[130]。根据中国人群研究结果[131-132]，超声心动", "10 m/s[130]。根据中国人群研究结果[131-132]，超声心动"],
        ]
        self.assertFalse(gate_matrix(matrix))

    def test_rejects_mostly_empty(self):
        matrix = [["", "", ""], ["a", "", ""]]
        self.assertFalse(gate_matrix(matrix))

    def test_accepts_real_matrix(self):
        matrix = [["降压药", "剂量"], ["硝普钠", "0.25mg"]]
        self.assertTrue(gate_matrix(matrix))

    def test_pads_ragged_rows_before_gate(self):
        # ragged rows (span 未展开) 也不该崩；稀疏短字符按密度拒收是预期。
        gate_matrix([["a", "b", "c"], ["d"]])

    def test_rejects_sparse_flat_prose(self):
        matrix = [["一", "", "二"], ["", "三", ""]]
        self.assertFalse(gate_matrix(matrix))

    def test_rejects_oversized_matrix(self):
        matrix = [[f"c{r}", "x"] for r in range(41)]
        self.assertFalse(gate_matrix(matrix))


class HtmlToMatrixTest(unittest.TestCase):
    def test_maps_html_table(self):
        html = "<table><tr><td>药名</td><td>剂量</td></tr><tr><td>硝普钠</td><td>10mg</td></tr></table>"
        matrix = html_to_matrix(html)
        self.assertEqual(matrix, [["药名", "剂量"], ["硝普钠", "10mg"]])

    def test_drops_empty_rows(self):
        html = "<table><tr><td></td></tr><tr><td>a</td><td>b</td></tr></table>"
        matrix = html_to_matrix(html)
        self.assertEqual(matrix, [["a", "b"]])

    def test_colspan_repeats_anchor_cell(self):
        # 表头合并单元格：结构模型的典型输出，丢 span 会让后续列整体左移。
        html = (
            "<table><tr><td colspan='2'>研究</td><td>率</td></tr>"
            "<tr><td>a</td><td>b</td><td>1</td></tr></table>"
        )
        self.assertEqual(
            html_to_matrix(html), [["研究", "研究", "率"], ["a", "b", "1"]]
        )

    def test_rowspan_fills_continuation_row(self):
        html = (
            "<table><tr><td rowspan='2'>指标</td><td>男</td><td>1</td></tr>"
            "<tr><td>女</td><td>2</td></tr></table>"
        )
        self.assertEqual(
            html_to_matrix(html), [["指标", "男", "1"], ["指标", "女", "2"]]
        )

    def test_ascii_roman_numeral_cell_is_normalized(self):
        # OCR 把 Ⅰ 读成 "I"；整格归一成 CJK 罗马数字，和正文写法一致。
        html = "<table><tr><td>I类</td><td>Ⅱ类</td></tr><tr><td>推荐</td><td>考虑</td></tr></table>"
        matrix = html_to_matrix(html)
        self.assertEqual(matrix[0], ["Ⅰ类", "Ⅱ类"])


class CaptionRegionTest(unittest.TestCase):
    def _page(self, lines: list[tuple[float, float, str]]):
        import fitz

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for x, y, text in lines:
            page.insert_text((x, y), text, fontsize=10, fontname="china-s")
        return doc, page

    def test_caption_band_found(self):
        from app.parsing.table_rec import find_caption_regions

        doc, page = self._page(
            [
                (300, 120, "表7 基于诊室血压的高血压诊断标准"),
                (300, 150, "血压类型"),
                (450, 150, "诊断阈值"),
                (300, 180, "诊室血压"),
                (450, 180, "≥140/90mmHg"),
            ]
        )
        bands = find_caption_regions(page)
        self.assertTrue(bands, "caption 行应产生一个区域")
        x0, y0, x1, y1 = bands[0]
        self.assertLess(y0, 150)
        self.assertGreater(y1, 180)
        doc.close()

    def test_no_caption_no_band(self):
        from app.parsing.table_rec import find_caption_regions

        doc, page = self._page([(72, 100, "正文段落没有表格标题。")])
        self.assertEqual(find_caption_regions(page), [])
        doc.close()


class TableRegionTest(unittest.TestCase):
    def _ruled_page(self, rules: list[tuple[float, float, float]], texts=()):
        import fitz

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for x0, x1, y in rules:
            page.draw_line((x0, y), (x1, y), width=0.8)
        for x, y, text in texts:
            page.insert_text((x, y), text, fontsize=10, fontname="china-s")
        return doc, page

    def test_prose_mention_of_table_is_not_a_caption(self):
        # 正文折行后以"表8、"开头，不是表格标题。
        import fitz

        from app.parsing.table_rec import find_caption_lines

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((520, 560), "表8、", fontsize=10, fontname="china-s")
        page.insert_text((305, 580), "表9)。影响高血压患者心血管预后的危险因素", fontsize=10, fontname="china-s")
        page.insert_text((120, 600), "表 3 全国高血压患病率调查", fontsize=10, fontname="china-s")
        captions = find_caption_lines(page)
        self.assertEqual([c[4] for c in captions], ["表3 全国高血压患病率调查"])
        doc.close()

    def test_column_width_table_is_detected(self):
        # 双栏页里的栏宽表：241pt = 40% 页宽，旧的全宽阈值会整张丢弃。
        from app.parsing.table_rec import find_hline_regions

        doc, page = self._ruled_page(
            [(45.8, 286.9, 429.6), (45.8, 286.9, 452.2), (45.8, 286.9, 558.5)]
        )
        regions = find_hline_regions(page)
        self.assertEqual(len(regions), 1)
        self.assertAlmostEqual(regions[0][0], 43.8, places=1)
        self.assertAlmostEqual(regions[0][3], 562.5, places=1)
        doc.close()

    def test_stacked_tables_split_at_caption(self):
        from app.parsing.table_rec import find_caption_lines, find_hline_regions

        doc, page = self._ruled_page(
            [
                (45.8, 548.9, 590.3),
                (45.8, 548.9, 604.4),
                (45.8, 548.9, 668.2),
                (45.8, 548.9, 698.2),
                (45.8, 548.9, 712.3),
                (45.8, 548.9, 752.0),
            ],
            [(266.9, 685.0, "表2 证据等级")],
        )
        captions = find_caption_lines(page)
        self.assertEqual(len(captions), 1)
        regions = find_hline_regions(page, captions)
        self.assertEqual(len(regions), 2, "相邻两表必须靠 caption 切开")
        doc.close()

    def test_bind_caption_prefers_nearest_and_ignores_prose(self):
        from app.parsing.table_rec import bind_caption

        region = (43.8, 602.8, 550.2, 692.4)
        captions = [
            (259.9, 380.2, 292.9, 406.3, "表3)。"),
            (197.0, 588.2, 398.3, 610.5, "表4不同研究中的高血压知晓率、治疗率与控制率"),
        ]
        bound = bind_caption(captions, region)
        self.assertIsNotNone(bound)
        self.assertTrue(bound[4].startswith("表4"))

    def test_footnote_below_band(self):
        import fitz

        from app.parsing.table_rec import find_table_footnote

        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 700), "注:a为患病粗率,b 为加权患病率。", fontsize=9, fontname="china-s")
        footnote = find_table_footnote(page, (43.8, 602.8, 550.2, 692.4))
        self.assertIsNotNone(footnote)
        self.assertIn("患病粗率", footnote[4])
        doc.close()


class SpliceTableBlocksTest(unittest.TestCase):
    def _block(self, text: str, page: int, bbox):
        return ParseBlock(
            type=BLOCK_TEXT,
            text=text,
            page_no=page,
            order=0,
            metadata={"bbox": list(bbox)},
        )

    def test_replaces_region_text_and_keeps_page_prose(self):
        from app.parsing.router import ParseRouter

        prose_top = self._block("正文段落一", 2, (45, 100, 550, 140))
        table_frag = self._block("全国高血压抽样调查", 2, (45, 610, 550, 640))
        prose_bottom = self._block("正文段落二", 2, (45, 700, 550, 740))
        table_block = ParseBlock(
            type=BLOCK_TABLE,
            text="表4 不同研究",
            page_no=2,
            order=0,
            table=[["a", "b"], ["1", "2"]],
        )
        entry = {
            "rect": (44.5, 602.8, 550.2, 692.4),
            "drop": [(44.5, 602.8, 550.2, 692.4)],
            "block": table_block,
        }
        merged = ParseRouter._splice_table_blocks(
            [prose_top, table_frag, prose_bottom], {2: [entry]}
        )
        self.assertEqual([b.text for b in merged], ["正文段落一", "表4 不同研究", "正文段落二"])


if __name__ == "__main__":
    unittest.main()
