"""Structure review: slicing, content-addressed cache, failure fallback.

Regression coverage for the parse-pipeline review optimization:
- large candidate lists are judged in parallel slices with global numbering
- successful reviews are cached by (profile, model, candidates) so a
  re-upload of the same file never re-pays the LLM review
- a slice that still fails after its retry sinks the whole review back to
  the deterministic splitter AND leaves the cache untouched
"""

import json
import re
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.services.chunk_service import heading_key
from app.services.structure_service import StructureService


class FakeLLM:
    """Minimal LLMClient stand-in: echoes listed candidates as confirmed."""

    def __init__(self, model: str = "light-test", fail_marker: str | None = None,
                 confirm_all: bool = True):
        self.model = model
        self.fail_marker = fail_marker
        self.confirm_all = confirm_all
        self.calls: list[str] = []

    def light_model(self) -> str:
        return self.model

    def api_url(self) -> str:
        return "http://fake.local/v1"

    async def _chat(self, prompt: str, **_: object) -> str:
        self.calls.append(prompt)
        if self.fail_marker and self.fail_marker in prompt:
            raise RuntimeError("simulated transient failure")
        listing = prompt.split("要求：", 1)[0]
        texts = re.findall(r"^\d+\. (.+)$", listing, re.MULTILINE)
        items = [{"text": text, "level": 2} for text in texts] if self.confirm_all else []
        return json.dumps({"headings": items}, ensure_ascii=False)


def make_parsed(candidate_count: int, extra: list[dict] | None = None) -> dict:
    blocks = [
        {"type": "heading", "page_no": 1, "text": f"1.{i} 测试章节标题第{i}项"}
        for i in range(candidate_count)
    ]
    return {"title": "指南", "blocks": blocks + (extra or [])}


class StructureReviewTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path, **overrides) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            **overrides,
        )
        settings.ensure_dirs()
        return settings

    async def test_slices_large_candidate_list_with_global_numbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            fake = FakeLLM()
            service = StructureService(settings, fake)
            parsed = make_parsed(150)

            confirmed = await service.confirm_headings(parsed)

            self.assertEqual(len(fake.calls), 3)  # 150 / slice 60
            expected = {heading_key(b["text"]) for b in parsed["blocks"]}
            self.assertEqual(set(confirmed), expected)
            # Global numbering must survive slicing: slice 2 starts at 61.
            second_listing = fake.calls[1].split("要求：", 1)[0]
            first_index = re.search(r"^(\d+)\.", second_listing, re.MULTILINE)
            self.assertEqual(first_index.group(1), "61")

    async def test_small_candidate_list_is_a_single_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            fake = FakeLLM()
            service = StructureService(settings, fake)

            confirmed = await service.confirm_headings(make_parsed(5))

            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(len(confirmed), 5)

    async def test_cache_hit_skips_llm_and_returns_same_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            first = FakeLLM()
            confirmed_a = await StructureService(settings, first).confirm_headings(
                make_parsed(70)
            )
            self.assertEqual(len(first.calls), 2)

            # Fresh service + fresh LLM sharing only the cache directory:
            # the review must come from disk, not memory or the same client.
            second = FakeLLM()
            confirmed_b = await StructureService(settings, second).confirm_headings(
                make_parsed(70)
            )
            self.assertEqual(len(second.calls), 0)
            self.assertEqual(confirmed_a, confirmed_b)

    async def test_cache_is_per_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            await StructureService(settings, FakeLLM(model="m1")).confirm_headings(
                make_parsed(40)
            )
            other = FakeLLM(model="m2")
            confirmed = await StructureService(settings, other).confirm_headings(
                make_parsed(40)
            )
            self.assertEqual(len(other.calls), 1)
            self.assertEqual(len(confirmed), 40)

    async def test_failed_slice_falls_back_and_leaves_cache_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            marker = "XFAILMARKER章节"
            # 149 numbered candidates + the marker = exactly the 150 cap, so
            # the marker lands in the last slice instead of being cut off.
            parsed = make_parsed(149, extra=[{"type": "heading", "page_no": 9,
                                              "text": marker}])
            failing = FakeLLM(fail_marker=marker)
            self.assertIsNone(
                await StructureService(settings, failing).confirm_headings(parsed)
            )
            # Two healthy slices + the poisoned slice's initial call + retry.
            self.assertEqual(len(failing.calls), 4)

            # A later healthy review must still run (failure cached nothing).
            healthy = FakeLLM()
            confirmed = await StructureService(settings, healthy).confirm_headings(parsed)
            self.assertEqual(len(healthy.calls), 3)
            self.assertIn(heading_key(marker), confirmed)

    async def test_confirm_nothing_returns_none_and_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            empty = FakeLLM(confirm_all=False)
            self.assertIsNone(
                await StructureService(settings, empty).confirm_headings(make_parsed(40))
            )
            # Not cached: a capable model gets its chance on the next parse.
            capable = FakeLLM()
            confirmed = await StructureService(settings, capable).confirm_headings(
                make_parsed(40)
            )
            self.assertEqual(len(capable.calls), 1)
            self.assertEqual(len(confirmed), 40)


if __name__ == "__main__":
    unittest.main()
