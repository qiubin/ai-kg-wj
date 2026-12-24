"""Optional LLM-based heading structure review (enhancement, never fallback).

The layout model both misses inline numbering headings ("1.3.5 过量饮酒")
and occasionally labels banners/captions as headings, so chunk sections get
mis-attributed. One cheap call to the light model reviews the candidate
heading list and confirms the subset that are real chapter headings; the
chunker then only trusts confirmed boundaries.

Any failure (no light model configured, network error, unparsable output)
returns None and the caller keeps the deterministic result — parsing must
never fail because of an enhancement pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.parsing.cache import ParseCache
from app.services.chunk_service import heading_key, is_heading_line, normalize_noise

logger = logging.getLogger("zoe-cdss")


# Bump when _SYSTEM or the review rules text changes, so cached results
# from an older prompt wording are never reused.
_REVIEW_PROFILE = "structure-v2"

_MAX_CANDIDATES = 600

_SYSTEM = (
    "你是中文文档结构分析助手。输入是按出现顺序编号的候选标题列表，"
    "来自医学指南/说明书的版面解析结果，其中可能混入页眉、图表题注、"
    "装饰性文字等非章节标题。请筛选出真正的章节标题。只输出 JSON。"
)


class StructureService:
    def __init__(self, settings: Settings, llm: LLMClient):
        self.settings = settings
        self.llm = llm
        # Confirmed-heading cache keyed by (profile, model, candidates); the
        # engine parse is content-hash cached already, this extends the same
        # idea to the LLM review so a re-upload never re-pays it.
        self.cache = ParseCache(settings.parsed_dir / "structure_cache")

    async def confirm_headings(
        self, parsed: dict[str, Any], timeout_seconds: int = 120
    ) -> dict[str, str] | None:
        """Return a mapping of heading key -> candidate text for confirmed
        chapter headings (keys are whitespace-insensitive).

        None means no review is available; callers keep deterministic
        heading behaviour in that case.

        The candidate list is reviewed in contiguous slices run in parallel
        (bounded by parser_structure_review_max_parallel): every candidate is
        an independent keep/reject judgement whose numbering carries the
        hierarchy context, so one long serial generation buys no accuracy —
        measured 150 candidates ≈ 29s in a single call versus roughly a
        third of that across three slices. A slice that still fails after
        one retry sinks the whole review back to the deterministic splitter:
        a partial confirmation would silently demote the unreviewed real
        headings, which is worse than no review at all.

        Successful reviews are cached by (profile, model, candidates). The
        engine parse is already content-hash cached, so re-uploading the
        same file would otherwise re-pay the full review on byte-identical
        candidates.

        The timeout bounds the whole sliced gather (default 120s):
        high-latency servers regularly take 20-65s for a 150-candidate
        listing, and a shorter budget made the review intermittently time
        out, silently degrading chunk sections.
        """
        model = self.llm.light_model()
        if not model:
            return None
        try:
            self.llm.api_url()
        except ValueError:
            return None

        max_candidates = max(
            150, int(getattr(self.settings, "parser_structure_review_max_candidates", _MAX_CANDIDATES))
        )
        candidates, overflowed = self._candidate_headings_with_overflow(
            parsed, max_candidates=max_candidates
        )
        if len(candidates) < 2:
            return None

        cache_key = self._cache_key(model, candidates)
        if self.settings.parser_structure_review_cache_enabled:
            cached = self.cache.get(cache_key)
            if cached is not None:
                valid = {heading_key(text) for text in candidates}
                keys = {
                    key: text
                    for key, text in (cached.get("keys") or {}).items()
                    if key in valid
                }
                if keys:
                    if overflowed:
                        for text in overflowed:
                            keys.setdefault(heading_key(text), text)
                    logger.info(
                        "structure review cache hit candidates=%d confirmed=%d model=%s",
                        len(candidates), len(keys), model,
                    )
                    return keys

        slice_size = max(30, int(self.settings.parser_structure_review_slice_size))
        slice_specs = [
            (candidates[i : i + slice_size], i + 1)
            for i in range(0, len(candidates), slice_size)
        ]
        gate = asyncio.Semaphore(
            max(1, int(self.settings.parser_structure_review_max_parallel))
        )

        def build_prompt(part: list[str], start_index: int) -> str:
            listing = "\n".join(
                f"{index}. {text}"
                for index, text in enumerate(part, start=start_index)
            )
            return (
                "候选标题列表：\n"
                f"{listing}\n\n"
                "要求：\n"
                "1. 只保留真正的章节/小节标题（如 \"1 我国人群高血压流行及防控现状\"、"
                "\"1.3.5 过量饮酒\"、\"第三章 诊断\"），剔除页眉页脚、图表题注、要点框题、装饰性文字\n"
                "2. text 必须与候选原文完全一致，不得改写或增删字符\n"
                "3. 返回格式：{\"headings\": [{\"text\": \"...\", \"level\": 1}]}，"
                "level 为 1-4 的整数\n"
                "4. 只返回 JSON 对象，不要输出其他内容"
            )

        async def review_slice(
            part: list[str], start_index: int
        ) -> dict[str, str] | None:
            prompt = build_prompt(part, start_index)
            for attempt in (1, 2):
                try:
                    async with gate:
                        result_text = await self.llm._chat(
                            prompt, system=_SYSTEM, model=model,
                            temperature=0.0, max_tokens=4096, json_mode=True,
                        )
                    keys = self._parse_confirmed(result_text, part)
                    if keys is not None:
                        return keys
                    logger.warning(
                        "structure review slice output unusable (attempt %d)",
                        attempt,
                    )
                except Exception as exc:
                    logger.warning(
                        "structure review slice failed (attempt %d): %s",
                        attempt, exc,
                    )
            return None

        try:
            slice_results = await asyncio.wait_for(
                asyncio.gather(*(
                    review_slice(part, start)
                    for part, start in slice_specs
                )),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "structure review timed out (keeping deterministic headings)"
            )
            return None

        if any(result is None for result in slice_results):
            return None

        confirmed: dict[str, str] = {}
        for result in slice_results:
            confirmed.update(result)
        if not confirmed:
            # A review that confirms nothing is almost certainly a prompt/model
            # failure; deterministic behaviour is the safer result.
            logger.info(
                "structure review confirmed nothing (keeping deterministic headings) model=%s",
                model,
            )
            return None
        logger.info(
            "structure review candidates=%d confirmed=%d slices=%d model=%s",
            len(candidates), len(confirmed), len(slice_specs), model,
        )
        if self.settings.parser_structure_review_cache_enabled:
            self.cache.put(cache_key, {"keys": confirmed, "model": model})
        # 若极端超长文档仍超出候选上限，保留未送审的后半段确定性标题（不再静默降级为正文）。
        if overflowed:
            for text in overflowed:
                confirmed.setdefault(heading_key(text), text)
        return confirmed

    @staticmethod
    def _cache_key(model: str, candidates: list[str]) -> str:
        digest = hashlib.sha256()
        digest.update(_REVIEW_PROFILE.encode("utf-8"))
        digest.update(model.encode("utf-8"))
        for text in candidates:
            digest.update(text.encode("utf-8"))
            digest.update(b"\x00")
        return digest.hexdigest()

    @staticmethod
    def _candidate_headings(
        parsed: dict[str, Any], max_candidates: int = _MAX_CANDIDATES
    ) -> list[str]:
        """Collect candidate heading texts in reading order (deduped)."""
        candidates, _ = StructureService._candidate_headings_with_overflow(
            parsed, max_candidates=max_candidates
        )
        return candidates

    @staticmethod
    def _candidate_headings_with_overflow(
        parsed: dict[str, Any], max_candidates: int = _MAX_CANDIDATES
    ) -> tuple[list[str], list[str]]:
        """Collect candidate headings; overflow beyond `max_candidates` is tracked separately."""
        candidates: list[str] = []
        overflowed: list[str] = []
        seen: set[str] = set()

        def add(text: str) -> None:
            text = normalize_noise(text)
            if not text or len(text) > 80:
                return
            key = heading_key(text)
            if key in seen:
                return
            seen.add(key)
            if len(candidates) < max_candidates:
                candidates.append(text)
            else:
                overflowed.append(text)

        # Include native PDF TOC bookmark titles first if present.
        for item in (parsed.get("metadata") or {}).get("toc") or []:
            if isinstance(item, dict) and item.get("title"):
                add(str(item["title"]))

        for block in parsed.get("blocks") or []:
            block_type = str(block.get("type") or "text").lower()
            if block_type == "heading":
                add(block.get("text") or "")
            elif block_type in ("text", "list"):
                first_line = str(block.get("text") or "").strip().split("\n", 1)[0]
                if is_heading_line(normalize_noise(first_line)):
                    add(first_line)
        return candidates, overflowed

    @staticmethod
    def _parse_confirmed(result_text: str, candidates: list[str]) -> dict[str, str] | None:
        """Map the model output back onto candidate texts it actually saw."""
        try:
            data = json.loads(LLMClient._extract_json(result_text))
        except (json.JSONDecodeError, TypeError):
            return None
        items = data.get("headings") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        candidate_map = {heading_key(text): text for text in candidates}
        confirmed: dict[str, str] = {}
        for item in items:
            if isinstance(item, dict):
                text = str(item.get("text") or "")
            else:
                text = str(item)
            key = heading_key(text)
            if key in candidate_map:
                confirmed[key] = candidate_map[key]
        return confirmed
