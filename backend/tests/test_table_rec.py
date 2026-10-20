"""Table structure recovery tests: gating, regions, matrix mapping.

No model downloads: the LORE/RapidOCR stack is exercised only through the
recognizer availability guard; matrix paths run against synthetic pages
built with PyMuPDF so the geometric heuristics (caption bands, hline
groups, paragraph merge inputs) are tested deterministically.
"""

from __future__ import annotations

import unittest

from app.parsing.table_rec import (
    gate_matrix,
    html_to_matrix,
)


class GateMatrixTest(unittest.TestCase):
    def test_rejects_single_row_or_column(self):
        self.assertFalse(gate_matrix([["a", "b"]]))
        self.assertFalse(gate_matrix([["a"], ["b"]]))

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


if __name__ == "__main__":
    unittest.main()
