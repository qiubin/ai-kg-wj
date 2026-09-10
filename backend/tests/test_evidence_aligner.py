"""Tests for the character-level evidence aligner (P1 grounding)."""

from __future__ import annotations

import unittest

from app.services.evidence_aligner import EvidenceAligner, align_in_text


def chunk(index: int, content: str, page_no: int = 1, section: str = "") -> dict:
    return {
        "chunk_index": index,
        "page_no": page_no,
        "section_title": section,
        "content": content,
    }


class AlignInTextTest(unittest.TestCase):
    def test_exact_substring(self):
        source = "高血压常用药物为氨氯地平，每日一次口服。"
        result = align_in_text(source, "氨氯地平")
        self.assertIsNotNone(result)
        start, end, score, status = result
        self.assertEqual(status, "exact")
        self.assertEqual(score, 1.0)
        self.assertEqual(source[start:end], "氨氯地平")

    def test_exact_ws_collapses_line_breaks(self):
        source = "用法用量：口服。一次5mg，\n每日一次。\n不良反应见说明书。"
        result = align_in_text(source, "一次5mg，每日一次。")
        self.assertIsNotNone(result)
        start, end, score, status = result
        self.assertEqual(status, "exact_ws")
        self.assertIn("5mg", source[start:end])

    def test_fuzzy_recovers_digit_variant(self):
        source = "推荐剂量为每次25mg，每周一次，睡前服用。"
        # LLM normalized 25mg → 2.5mg? No — use a genuinely fuzzy case:
        # 全角/半角与标点差异 + 一个字符不同。
        result = align_in_text(source, "推荐剂量每次２５ｍｇ，每星期一次", threshold=0.6)
        if result is None:
            self.fail("fuzzy alignment should tolerate width/punct variants")
        start, end, score, status = result
        self.assertGreaterEqual(score, 0.6)
        self.assertIn("剂量", source[start:end])

    def test_miss_returns_none(self):
        source = "本品适用于成人慢性荨麻疹的治疗。"
        self.assertIsNone(align_in_text(source, "儿童用药安全性尚未确立"))

    def test_short_quote_requires_exact(self):
        source = "血压目标值为130/80 mmHg以下。"
        # 2 tokens cannot be fuzzily aligned; exact still works.
        self.assertIsNotNone(align_in_text(source, "130/80"))
        self.assertIsNone(align_in_text(source, "140/90"))


class EvidenceAlignerTest(unittest.TestCase):
    CHUNKS = [
        chunk(0, "【药品名称】通用名称：阿托伐他汀钙片。商品名：立普妥。"),
        chunk(1, "【规格】20mg*7片/盒，铝塑板包装。有效期24个月。"),
        chunk(2, "【用法用量】口服，常用起始剂量10mg，每日一次，\n剂量范围10-80mg/日。"),
        chunk(3, "【注意事项】治疗期间应定期监测肝功能。"),
    ]

    def setUp(self):
        self.aligner = EvidenceAligner(self.CHUNKS)

    def test_locates_across_chunks_with_page_and_section(self):
        match = self.aligner.locate("阿托伐他汀钙片")
        self.assertIsNotNone(match)
        self.assertEqual(match.chunk_index, 0)
        self.assertEqual(match.status, "exact")

    def test_ws_match_inside_chunk_two(self):
        match = self.aligner.locate("起始剂量10mg，每日一次")
        self.assertIsNotNone(match)
        self.assertEqual(match.chunk_index, 2)
        self.assertIn("10mg", self.CHUNKS[2]["content"][match.start : match.end])

    def test_ungrounded_value_returns_none(self):
        self.assertIsNone(self.aligner.locate("该药未在本品说明书中提及"))

    def test_empty_and_tiny_values(self):
        self.assertIsNone(self.aligner.locate(""))
        self.assertIsNone(self.aligner.locate("a"))

    def test_many_values_fast(self):
        """Performance guard: 40 values over 120 chunks must stay well under
        a second per value on CPU (exact tier dominates in real docs)."""
        import time

        big = [
            chunk(i % 4, f"第{i}段：慢性心力衰竭患者推荐{10 + i % 50}mg每日一次口服。" * 3, page_no=i // 4 + 1)
            for i in range(120)
        ]
        fast_aligner = EvidenceAligner(big)
        started = time.perf_counter()
        for i in range(40):
            fast_aligner.locate(f"{10 + i % 50}mg每日一次口服")
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed / 40, 0.05, f"average locate too slow: {elapsed / 40:.4f}s")

    def test_pathological_miss_is_bounded(self):
        """Regression guard (production incident): a long paraphrased value
        that never matches must degrade quickly instead of grinding through
        every fuzzy window — the wall-clock budget caps each locate() call."""
        import time

        # Dense medical prose: maximal single-char token overlap with any
        # medical value, so the Counter pre-screen almost never rejects.
        text = (
            "高血压患者常合并血脂异常，治疗期间应定期监测肝肾功能、血糖血脂水平，"
            "并根据患者具体情况调整降压药物的剂量与种类，注意观察不良反应。"
        )
        dense = [chunk(i, text + f"段落{i}。" * 20) for i in range(60)]
        aligner = EvidenceAligner(dense)
        ungrounded = (
            "本品不良反应发生率随剂量增加而升高，常见外周水肿、头痛、面部潮红、"
            "心悸、牙龈增生以及踝部水肿，罕见横纹肌溶解和血管神经性水肿表现。"
        )
        started = time.perf_counter()
        match = aligner.locate(ungrounded)
        elapsed = time.perf_counter() - started
        self.assertIsNone(match)
        self.assertLess(
            elapsed, 1.5,
            f"pathological miss took {elapsed:.2f}s — time budget not enforced",
        )


if __name__ == "__main__":
    unittest.main()
