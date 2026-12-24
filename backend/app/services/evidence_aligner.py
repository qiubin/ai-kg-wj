"""Character-level evidence grounding for extracted knowledge values.

Ports the two-tier alignment strategy from google/langextract's resolver
(WordAligner) to Chinese medical documents: every extracted property value is
mapped back to an exact character span inside one of the document chunks, so
reviewers can see where each fact came from and weak alignments are flagged
(``status="fuzzy"``) instead of silently accepted.

Tiers
-----
1. ``exact``    — verbatim substring of the chunk text.
2. ``exact_ws`` — substring after normalizing width, Roman grades and whitespace (PDF line breaks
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
import unicodedata
from collections import Counter, deque
from dataclasses import dataclass, replace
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
    status: str   # exact | exact_ws | citation | fuzzy | name_only
    quote: str = ""  # source[start:end] verbatim


def _tokenize(text: str) -> list[tuple[str, int]]:
    """Lowercase tokens with their start offsets: [(token, char_start)]."""
    return [(m.group(0).lower(), m.start()) for m in _TOKEN_RE.finditer(text or "")]


def _fold(ch: str) -> str:
    # Avoid unrestricted NFKC: superscripts, circled digits and fractions
    # carry information in numeric results and footnotes.
    if "\uff01" <= ch <= "\uff5e" or "\u2160" <= ch <= "\u217f":
        ch = unicodedata.normalize("NFKC", ch)
    return ch.lower()


def _compact_with_map(text: str) -> tuple[str, list[int]]:
    chars, mapping = [], []
    for index, ch in enumerate(text):
        if ch.isspace():
            continue
        normalized = _fold(ch)
        chars.append(normalized)
        mapping.extend([index] * len(normalized))
    return "".join(chars), mapping


_CITATION = re.compile(r"(?<=[\u3400-\u9fffA-Za-z)）])\[\d{1,3}(?:[-,～~]\d{1,3})*\](?=[。,;:、)（(！？])")


_STANDALONE_REF = re.compile(r"(?<=[\u3400-\u9fff])\[\d{1,3}\](?=[\u3400-\u9fff])")


def _without_references(compact, source):
    text, offsets = compact
    if "[" not in text:
        return None
    pieces, mapping = [], []
    start = 0
    spans = [m.span() for m in _CITATION.finditer(text)]
    # PDF superscripts may be extracted on a separate line inside a Chinese
    # word. Never skip a bracketed value next to a number, unit or operator.
    for match in _STANDALONE_REF.finditer(text):
        left = source[offsets[match.start()-1]+1:offsets[match.start()]]
        right = source[offsets[match.end()-1]+1:offsets[match.end()]]
        if "\n" in left and "\n" in right:
            spans.append(match.span())
    for left, right in sorted(spans):
        pieces.append(text[start:left])
        mapping.extend(offsets[start:left])
        start = right
    if not start:
        return None
    pieces.append(text[start:])
    mapping.extend(offsets[start:])
    return "".join(pieces), mapping


def literal_action_in(source: str, action: str) -> bool:
    """Verify an action without accepting a fuzzy or truncated recommendation."""
    key = _compact_with_map(action)[0]
    if not key:
        return False
    compact = _compact_with_map(source)
    if _exact_span(source, action, compact, key):
        return True
    if len(key) < 12 or "[" in key:
        return False
    without_refs = _without_references(compact, source)
    return bool(without_refs and _exact_span(source, action, without_refs, key))


def _bounds_ok(text, start, end):
    if start and text[start].isascii() and text[start].isalpha():
        if text[start-1].isascii() and text[start-1].isalpha():
            return False
        if text[start-1] == "非":
            return False
    if end < len(text) and text[end-1].isascii() and text[end-1].isalpha():
        if text[end].isascii() and text[end].isalpha():
            return False
    # 5 mg inside 25 mg or 0.5 mg is never evidence for 5 mg.
    if start and text[start].isdigit() and (text[start-1].isdigit()
            or (start >= 2 and text[start-1] in ".．" and text[start-2].isdigit())):
        return False
    if end < len(text) and text[end-1].isdigit() and (text[end].isdigit()
            or (text[end] in ".．" and end+1 < len(text) and text[end+1].isdigit())):
        return False
    if start and text[start-1] in "不未无非禁" and text[start:end].startswith(
            ("推荐", "建议", "适用", "可用", "支持", "确诊", "阳性", "宜", "应当")):
        return False
    return True


def _same_digit_groups(source: str, supplied: str) -> bool:
    """Numeric whitespace is meaningful. Never convert 4 000 into 4000 or 40 00."""
    if not re.search(r"\d[ \t]+\d", source) and not re.search(r"\d[ \t]+\d", supplied):
        return True
    if "\t" in source or "\t" in supplied:
        return False
    groups = r"\d+(?: +\d+)+"
    return re.findall(groups, source) == re.findall(groups, supplied)


def _exact_span(text, value, compact, key):
    pos = text.find(value)
    while pos != -1:
        end = pos + len(value)
        if _bounds_ok(text, pos, end):
            return pos, end, 1., "exact"
        pos = text.find(value, pos+1)
    folded, offsets = compact
    pos = folded.find(key) if key else -1
    while pos != -1:
        last = pos+len(key)-1
        start, end = offsets[pos], offsets[last]+1
        if ((not pos or offsets[pos-1] != start)
                and (last+1 == len(offsets) or offsets[last+1] != end-1)
                and _bounds_ok(text, start, end)
                and _same_digit_groups(text[start:end], value)):
            return start, end, 1., "exact_ws"
        pos = folded.find(key, pos+1)
    return None


# Fuzzy spans are suggestions only. Guard polarity, quantities and units
# even when SequenceMatcher finds all the remaining words in order.
_CRITICAL = re.compile(r"[<>≤≥=±%+−~～/\-]|[0-9]+(?:\.[0-9]+)?|[a-zμµ]+|[不禁无未否非勿忌]|阴性|阳性|升高|降低|增加|减少")


def _fuzzy_ok(text, quote, start, end):
    if not _bounds_ok(text, start, end) or re.search(r"\d[ 	]+\d", text[start:end]):
        return False
    def signature(s):
        folded, _ = _compact_with_map(s)
        return _CRITICAL.findall(folded.replace("μ", "µ"))
    return signature(text[start:end]) == signature(quote)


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
            if start % 256 == 0 and time.perf_counter() >= deadline:
                if not best_size or best_score < threshold:
                    return None
                return best_start, best_size, round(best_score, 3)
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
                if best_size == 0 or best_score < threshold:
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

    match = _exact_span(source, quote, _compact_with_map(source), _compact_with_map(quote)[0])
    if match:
        return match

    src_tokens = _tokenize(source)
    q_tokens = [tok for tok, _ in _tokenize(quote)]
    found = _best_fuzzy_window(src_tokens, q_tokens, threshold)
    if found is None:
        return None
    start_token, size, ratio = found
    char_start = src_tokens[start_token][1]
    end_token = src_tokens[start_token + size - 1]
    end = end_token[1] + len(end_token[0])
    if not _fuzzy_ok(source, quote, char_start, end):
        return None
    return char_start, end, ratio, "fuzzy"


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
        self._by_index = {}
        self._previous_table = {}
        previous = None
        for pos, chunk in enumerate(self._chunks):
            index = int(chunk["chunk_index"] if chunk.get("chunk_index") is not None else pos)
            self._by_index.setdefault(index, chunk)
            if str(chunk.get("content") or "").startswith("[TABLE]"):
                self._previous_table[index] = previous
                previous = chunk
        self._compact: list[tuple[str, list[int]]] = [
            _compact_with_map(str(chunk.get("content") or "")) for chunk in self._chunks
        ]
        self._references = [
            _without_references(c, str(chunk["content"])) for c, chunk in zip(self._compact, self._chunks)
        ]
        self._tokens: list[list[tuple[str, int]]] = [
            _tokenize(str(chunk.get("content") or "")) for chunk in self._chunks
        ]

    def _match(
        self, chunk_pos: int, value: str, deadline: float | None = None,
        fuzzy: bool = True, key: str | None = None, skip_refs: bool = False,
    ) -> SpanMatch | None:
        chunk = self._chunks[chunk_pos]
        content = str(chunk.get("content") or "")
        if not content:
            return None

        folded = self._references[chunk_pos] if skip_refs else self._compact[chunk_pos]
        if not folded:
            return None
        exact = _exact_span(content, value, folded, key or _compact_with_map(value)[0])
        if exact:
            start, end, score, status = exact
            if skip_refs:
                status = "citation"
        elif fuzzy:
            found = _best_fuzzy_window(
                self._tokens[chunk_pos], [tok for tok, _ in _tokenize(value)],
                self.threshold, deadline=deadline,
            )
            if found is None:
                return None
            start_token, size, score = found
            start = self._tokens[chunk_pos][start_token][1]
            end_token = self._tokens[chunk_pos][start_token + size - 1]
            end = end_token[1]+len(end_token[0])
            if not _fuzzy_ok(content, value, start, end):
                return None
            status = "fuzzy"
        else:
            return None
        page = int(chunk.get("page_no") or 0)
        for offset, page_no in (chunk.get("source_page_offsets")
                                or (chunk.get("metadata") or {}).get("source_page_offsets") or []):
            if offset <= start:
                page = int(page_no)
        return SpanMatch(
            chunk_index=int(chunk["chunk_index"] if chunk.get("chunk_index") is not None else chunk_pos),
            page_no=page,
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
        key = _compact_with_map(cleaned)[0]
        for pos in range(len(self._chunks)):
            match = self._match(pos, cleaned, fuzzy=False, key=key)
            if match is not None:
                return match

        # Keep bibliographic numbers in the returned source span. An omitted
        # reference is distinct from changing a quantity or a recommendation.
        if len(key) >= 12 and "[" not in key:
            for pos, folded in enumerate(self._references):
                if folded and key in folded[0]:
                    match = self._match(pos, cleaned, fuzzy=False, key=key, skip_refs=True)
                    if match:
                        return match

        # Phase 2: fuzzy over the highest-overlap candidates only.
        value_tokens = [tok for tok, _ in _tokenize(cleaned)]
        if len(value_tokens) < 3 or len(value_tokens) > _MAX_FUZZY_VALUE_TOKENS:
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

    def ambiguous_context(self, quote: str) -> bool:
        """Ignore overlapping copies within one scope, but detect differing qualifiers."""
        key = _compact_with_map(quote)[0]
        if not key:
            return False
        contexts = set()
        for chunk, (folded, offsets) in zip(self._chunks, self._compact):
            pos = folded.find(key)
            while pos >= 0:
                content = chunk["content"]
                prefix = content[max(0, offsets[pos]-100):offsets[pos]]
                clause = re.split(r"[。；！？\n]", prefix)[-1]
                contexts.add((chunk.get("section_title") or "", _compact_with_map(clause)[0]))
                if len(contexts) > 1:
                    return True
                pos = folded.find(key, pos + len(key))
        return False

    def page_fragments(self, span: dict[str, Any]) -> list[dict[str, Any]]:
        """Give each page of a continuous chunk its own link, without changing match confidence."""
        if span.get("status") not in {"exact", "exact_ws", "citation"}:
            return []
        chunk = self.chunk_at(span["chunk_index"]) or {}
        offsets = chunk.get("source_page_offsets") or (chunk.get("metadata") or {}).get("source_page_offsets")
        if not offsets:
            return []
        start, end = span["start"], span["end"]
        breaks = [(start, span["page_no"])]
        for off, page in offsets:
            if start < off < end and page != breaks[-1][1]:
                if off <= breaks[-1][0]:
                    return []
                breaks.append((off, page))
        if len(breaks) == 1:
            return []
        parts = []
        for i, (lo, page) in enumerate(breaks):
            hi = breaks[i+1][0] if i+1 < len(breaks) else end
            parts.append(dict(chunk_index=span["chunk_index"], page_no=page,
                              section_title=span.get("section_title", ""), start=lo, end=hi,
                              quote=span["quote"][lo-start:hi-start]))
        return parts

    def locate_continuation(self, value: str) -> dict[str, Any] | None:
        """Find one uninterrupted sentence across consecutive eligible text chunks.

        A split proof is for review only. Each fragment has its own page and
        local offsets. Never manufacture a contiguous single-page source span.
        """
        if not 16 <= len(value) <= 768:
            return None
        key = _compact_with_map(value)[0]
        if len(key) < 16 or "\t" in value:
            return None
        result = None
        for pos in range(len(self._chunks) - 1):
            if key not in self._compact[pos][0][-len(key):] + self._compact[pos+1][0][:len(key)]:
                continue
            left, right = self._chunks[pos:pos + 2]
            index = left.get("chunk_index")
            if index is None or right.get("chunk_index") != index + 1:
                continue
            if not left.get("page_no") or (int(right.get("page_no") or 0) - int(left["page_no"])) not in (0, 1):
                continue
            if (left.get("section_title") or "") != (right.get("section_title") or ""):
                continue
            if any(c["content"].lstrip().startswith("[TABLE]") for c in (left, right)):
                continue
            a, b = left["content"].rstrip(), right["content"].lstrip()
            if (a[-1] in "。；;.!！?？:：" or b[0] in "【#•" or
                    re.match(r"(?:第[一二三四五六七八九十\d]+[章节]|\d+(?:\.\d+)*[、.．\s])", b)):
                continue
            if a[-1].isdigit() and (b[0].isdigit() or b[0] in ".．"):
                continue
            left_tail = a[-len(value) - 32:]
            right_head = b[:len(value) + 32]
            combined = left_tail + right_head
            folded = _compact_with_map(combined)
            if key not in folded[0]:
                continue
            match = _exact_span(combined, value, folded, key)
            if not match:
                continue
            lo, hi, _, _ = match
            split = len(left_tail)
            if not (lo + 5 <= split <= hi - 5) or "\t" in combined[lo:hi]:
                continue
            if result is not None:
                return None
            parts = []
            for chunk, start, end in (
                (left, len(a) - split + lo, len(a)),
                (right, len(right["content"]) - len(b), len(right["content"]) - len(b) + hi - split),
            ):
                page = chunk["page_no"]
                offsets = chunk.get("source_page_offsets") or (chunk.get("metadata") or {}).get("source_page_offsets") or []
                for offset, number in offsets:
                    if start < offset < end:
                        return None
                    if offset <= start:
                        page = number
                parts.append(dict(chunk_index=chunk["chunk_index"], page_no=page,
                                  section_title=chunk.get("section_title") or "", start=start, end=end,
                                  quote=chunk["content"][start:end]))
            if parts[1]["page_no"] - parts[0]["page_no"] not in (0, 1):
                return None
            result = dict(status="split", fragments=parts, quote=combined[lo:hi],
                          page_no=parts[0]["page_no"], chunk_index=index, section_title=left.get("section_title") or "")
        return result

    def structured_relation(self, start: str, kind: str, end: str) -> str:
        """Return an explicit contiguous key/value record, never infer from proximity."""
        labels = {
            "HAS_SYMPTOM": {"症状", "临床症状"},
            "RECOMMEND_DRUG": {"推荐药品", "推荐用药", "推荐药物"},
            "RECOMMEND_CHECK": {"推荐检查", "推荐检查项目"},
            "RECOMMEND_LAB_CHECK": {"推荐检验", "推荐检验项目"},
        }
        if kind not in labels or not start or not end:
            return ""
        matches = []
        for chunk in self._chunks:
            text = str(chunk.get("content") or "")
            if start not in text or end not in text:
                continue
            record = []
            for line in text.splitlines(keepends=True):
                field = re.fullmatch(r"([^：:\s]{1,14})[：:]\s*(.+)", line.strip())
                if not field:
                    record.clear()
                    continue
                key, value = field.groups()
                if key in {"疾病", "疾病名称", "病种"}:
                    record = [line] if value == start else []
                elif record and key in labels[kind]:
                    if end in [v.strip() for v in re.split(r"[、,，;；]", value)]:
                        matches.append("".join([*record, line]).strip())
                    record.clear()
                elif record and key in set().union(*labels.values()):
                    record.append(line)
                else:
                    record.clear()
        return matches[0] if len(matches) == 1 else ""

    def locate_mention(self, name: str, quote: str) -> SpanMatch | None:
        """A literal mention can locate a node, never substantiate its attributes."""
        original = self.locate(quote)
        if original and original.status != "fuzzy":
            return original
        literal = self.locate(name)
        if literal and literal.status in {"exact", "exact_ws"}:
            return replace(literal, status="name_only")
        return original

    def chunk_at(self, chunk_index: int) -> dict[str, Any] | None:
        """The raw chunk dict for a located span (sentence expansion use)."""
        return self._by_index.get(chunk_index)

    def complete_recommendation(self, span: dict[str, Any]) -> dict[str, Any] | None:
        """Attach an adjacent grade only to a unique, aligned source location."""
        from app.services.recommendation_evidence import complete_grade_span

        index = span["chunk_index"]
        chunk = self.chunk_at(index)
        if not chunk:
            return None
        extended = complete_grade_span(chunk, span, self._previous_table.get(index))
        if extended is None:
            return None
        key = _compact_with_map(span["quote"])[0]
        found = 0
        for text, _ in self._compact:
            found += text.count(key)
            if found > 1:
                return None
        return extended if found == 1 else None
