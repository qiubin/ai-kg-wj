"""Character-level evidence grounding for extracted knowledge values.

Ports the two-tier alignment strategy from google/langextract's resolver
(WordAligner) to Chinese medical documents: every extracted property value is
mapped back to an exact character span inside one of the document chunks, so
reviewers can see where each fact came from and weak alignments are flagged
(``status="fuzzy"``) instead of silently accepted.

Tiers
-----
1. ``exact``    — verbatim substring of the chunk text.
2. ``exact_ws`` — substring after collapsing all whitespace (PDF line breaks
   split sentences mid-word; the LLM quote usually has none).
3. ``fuzzy``    — sliding token-window scan. A Counter-intersection pre-screen
   discards windows that cannot reach the acceptance threshold before the
   expensive SequenceMatcher runs (same trick as langextract's WordAligner);
   accepted when matched/quote tokens >= threshold (default 0.75).

Tokens: CJK characters stand alone, latin/digit runs are single tokens,
everything else is ignored. All matching is lowercase.
"""

from __future__ import annotations

import difflib
import re
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any

# CJK ideographs (incl. ext-A) individually + latin/digit runs.
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:\.[0-9]+)?|[\u3400-\u9fff]")

# Hard wall-clock budget per locate() call. Chinese single-char tokens overlap
# so heavily between a medical value and ANY medical chunk that the Counter
# pre-screen rarely rejects, and unbounded SequenceMatcher scans measured at
# ~16s/value in production (blocking the event loop for minutes per job).
# The budget keeps grounding strictly best-effort: when time runs out the
# best window found so far wins, or the value stays ungrounded.
_FUZZY_TIME_BUDGET_SECONDS = 0.15
# Fuzzy alignment on very long values is both slow and semantically useless
# (long synthesized sentences never map cleanly onto one source span).
_MAX_FUZZY_VALUE_TOKENS = 60


@dataclass(frozen=True)
class SpanMatch:
    """Where a quoted value lives inside one source chunk."""

    chunk_index: int
    page_no: int
    section_title: str
    start: int  # char offset into chunk content (inclusive)
    end: int    # exclusive
    score: float  # fraction of quote tokens matched (1.0 for exact tiers)
    status: str   # exact | exact_ws | fuzzy
    quote: str = ""  # source[start:end] verbatim


def _tokenize(text: str) -> list[tuple[str, int]]:
    """Lowercase tokens with their start offsets: [(token, char_start)]."""
    return [(m.group(0).lower(), m.start()) for m in _TOKEN_RE.finditer(text or "")]


def _compact_with_map(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed lowercase text plus compact->original index map."""
    chars: list[str] = []
    mapping: list[int] = []
    for index, ch in enumerate(text or ""):
        if not ch.isspace():
            chars.append(ch.lower())
            mapping.append(index)
    return "".join(chars), mapping


def _best_fuzzy_window(
    src_tokens: list[tuple[str, int]],
    q_tokens: list[str],
    threshold: float,
    max_window_factor: float = 1.5,
    deadline: float | None = None,
) -> tuple[int, int, float] | None:
    """Find the source token window best matching the quote tokens.

    Returns ``(start_token, size, ratio)`` or None when nothing reaches
    threshold. Window sizes are bounded to [len(q), len(q)*max_window_factor].

    Cost guards (see module docstring): the sliding-window intersection count
    is maintained incrementally (O(1) per slide instead of a fresh Counter
    AND per position — that prescreen alone measured 22s per value), and an
    absolute wall-clock ``deadline`` aborts the sweep — pathological inputs
    degrade to "no fuzzy grounding" instead of stalling the caller.
    """
    n_q = len(q_tokens)
    n_s = len(src_tokens)
    if n_q < 3 or n_q > _MAX_FUZZY_VALUE_TOKENS or n_s < n_q:
        return None
    q_counts = Counter(q_tokens)
    min_overlap = max(1, int(n_q * threshold))
    max_size = min(n_s, max(n_q, int(n_q * max_window_factor)))
    matcher = difflib.SequenceMatcher(autojunk=False, b=q_tokens)
    if deadline is None:
        deadline = time.perf_counter() + _FUZZY_TIME_BUDGET_SECONDS

    best_score = 0.0
    best_start = 0
    best_size = 0
    for size in range(n_q, max_size + 1):
        window: deque[str] = deque(tok for tok, _ in src_tokens[:size])
        counts: dict[str, int] = dict(Counter(window))
        # Incremental multiset-intersection size between `counts` and the
        # fixed q_counts: sum over tokens of min(counts[t], q_counts[t]).
        overlap = sum(min(c, q_counts.get(t, 0)) for t, c in counts.items())
        for start in range(n_s - size + 1):
            if start > 0:
                old = src_tokens[start - 1][0]
                if counts[old] <= q_counts.get(old, 0):
                    overlap -= 1
                counts[old] -= 1
                new = src_tokens[start + size - 1][0]
                if counts.get(new, 0) < q_counts.get(new, 0):
                    overlap += 1
                counts[new] = counts.get(new, 0) + 1
                window.popleft()
                window.append(new)
            # O(1) pre-screen with the incrementally maintained intersection.
            if overlap < min_overlap:
                continue
            matcher.set_seq1(list(window))
            matched = sum(block.size for block in matcher.get_matching_blocks())
            ratio = matched / n_q
            if ratio > best_score:
                best_score = ratio
                best_start = start
                best_size = size
                if ratio >= 0.999:
                    return best_start, best_size, round(best_score, 3)
            if time.perf_counter() >= deadline:
                if best_size == 0:
                    return None
                return best_start, best_size, round(best_score, 3)
    if best_size == 0 or best_score < threshold:
        return None
    return best_start, best_size, round(best_score, 3)


def align_in_text(
    source: str, quote: str, threshold: float = 0.75
) -> tuple[int, int, float, str] | None:
    """Align ``quote`` inside ``source`` -> (start, end, score, status)."""
    if not source or not quote:
        return None

    index = source.find(quote)
    if index != -1:
        return index, index + len(quote), 1.0, "exact"

    compact_src, src_map = _compact_with_map(source)
    compact_quote, _ = _compact_with_map(quote)
    if compact_quote:
        pos = compact_src.find(compact_quote)
        if pos != -1:
            return (
                src_map[pos],
                src_map[pos + len(compact_quote) - 1] + 1,
                1.0,
                "exact_ws",
            )

    src_tokens = _tokenize(source)
    q_tokens = [tok for tok, _ in _tokenize(quote)]
    found = _best_fuzzy_window(src_tokens, q_tokens, threshold)
    if found is None:
        return None
    start_token, size, ratio = found
    char_start = src_tokens[start_token][1]
    end_token = src_tokens[start_token + size - 1]
    return char_start, end_token[1] + len(end_token[0]), ratio, "fuzzy"


class EvidenceAligner:
    """Locate extracted values across a document's chunks.

    Exact tiers run over every chunk in reading order (plain C ``find``, very
    cheap). The fuzzy tier runs only over the few chunks with the highest
    token overlap with the value, keeping per-value cost bounded.
    """

    def __init__(
        self,
        chunks: list[dict[str, Any]],
        threshold: float = 0.75,
        fuzzy_candidates: int = 2,
    ):
        self.threshold = threshold
        self.fuzzy_candidates = max(1, fuzzy_candidates)
        self._chunks = [
            chunk for chunk in chunks if str(chunk.get("content") or "").strip()
        ]
        self._compact: list[tuple[str, list[int]]] = [
            _compact_with_map(str(chunk.get("content") or "")) for chunk in self._chunks
        ]
        self._tokens: list[list[tuple[str, int]]] = [
            _tokenize(str(chunk.get("content") or "")) for chunk in self._chunks
        ]

    def _match(
        self, chunk_pos: int, value: str, deadline: float | None = None,
        fuzzy: bool = True,
    ) -> SpanMatch | None:
        chunk = self._chunks[chunk_pos]
        content = str(chunk.get("content") or "")
        if not content:
            return None

        index = content.find(value)
        if index != -1:
            start, end, score, status = index, index + len(value), 1.0, "exact"
        else:
            compact_src, src_map = self._compact[chunk_pos]
            compact_value, _ = _compact_with_map(value)
            pos_ws = (
                compact_src.find(compact_value)
                if compact_value and len(compact_src) >= len(compact_value)
                else -1
            )
            if pos_ws != -1:
                start = src_map[pos_ws]
                end = src_map[pos_ws + len(compact_value) - 1] + 1
                score, status = 1.0, "exact_ws"
            elif fuzzy:
                found = _best_fuzzy_window(
                    self._tokens[chunk_pos],
                    [tok for tok, _ in _tokenize(value)],
                    self.threshold,
                    deadline=deadline,
                )
                if found is None:
                    return None
                start_token, size, ratio = found
                start = self._tokens[chunk_pos][start_token][1]
                end_token = self._tokens[chunk_pos][start_token + size - 1]
                end = end_token[1] + len(end_token[0])
                score, status = ratio, "fuzzy"
            else:
                return None

        return SpanMatch(
            chunk_index=int(chunk.get("chunk_index") or chunk_pos),
            page_no=int(chunk.get("page_no") or 0),
            section_title=str(chunk.get("section_title") or "").strip(),
            start=start,
            end=end,
            score=score,
            status=status,
            quote=content[start:end],
        )

    def locate(self, value: str) -> SpanMatch | None:
        """Find the best span for ``value``; None when unaligned.

        Cost structure (production incident hardening): the exact tiers scan
        every chunk with plain C-level ``find`` and no time budget; the fuzzy
        tier runs on at most `fuzzy_candidates` chunks under ONE shared
        wall-clock budget for the whole call — never per chunk.
        """
        cleaned = str(value or "").strip()
        if len(cleaned) < 2:
            return None

        # Phase 1: exact / whitespace-exact across all chunks.
        for pos in range(len(self._chunks)):
            match = self._match(pos, cleaned, fuzzy=False)
            if match is not None:
                return match

        # Phase 2: fuzzy over the highest-overlap candidates only.
        value_tokens = [tok for tok, _ in _tokenize(cleaned)]
        if len(value_tokens) < 3:
            return None
        value_counts = Counter(value_tokens)
        overlaps: list[tuple[int, int]] = []
        for pos, tokens in enumerate(self._tokens):
            if not tokens:
                continue
            counts = Counter(tok for tok, _ in tokens)
            overlap = sum(min(c, value_counts.get(t, 0)) for t, c in counts.items())
            if overlap:
                overlaps.append((overlap, pos))
        if not overlaps:
            return None
        overlaps.sort(reverse=True)

        best: SpanMatch | None = None
        deadline = time.perf_counter() + _FUZZY_TIME_BUDGET_SECONDS
        for _, pos in overlaps[: self.fuzzy_candidates]:
            if time.perf_counter() >= deadline:
                break
            match = self._match(pos, cleaned, deadline=deadline)
            if match is not None and (best is None or match.score > best.score):
                best = match
        return best

    def chunk_at(self, chunk_index: int) -> dict[str, Any] | None:
        """The raw chunk dict for a located span (sentence expansion use)."""
        for pos, chunk in enumerate(self._chunks):
            if int(chunk.get("chunk_index") or pos) == chunk_index:
                return chunk
        return None
