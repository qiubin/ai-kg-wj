"""Inverted-index evidence retrieval (v2).

Drop-in replacement for `evidence_retrieval_service.EvidenceRetriever` with
the same public API, but with a per-document posting-list index so field
queries do not rescan every chunk.  Chinese text is segmented with jieba when
available and falls back to character bigrams otherwise.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Any

try:  # optional acceleration for Chinese medical vocabulary
    import jieba  # type: ignore

    jieba.setLogLevel(20)
except Exception:  # pragma: no cover - jieba is optional
    jieba = None


_TERM_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*|[\u4e00-\u9fff]+|\d+(?:\.\d+)?")
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class FieldQuery:
    field_id: str
    label: str
    kind: str  # property | content | document_meta
    query: str


@dataclass(frozen=True)
class EvidenceChunk:
    content: str
    page_no: int
    section_title: str
    chunk_index: int
    score: float


def _terms(text: str) -> list[str]:
    """Tokenize English words and Chinese text without a hard dependency."""
    terms: list[str] = []
    source = text or ""
    if jieba is not None:
        for match in _TERM_RE.finditer(source.lower()):
            token = match.group(0)
            if "\u4e00" <= token[0] <= "\u9fff":
                terms.extend(seg for seg in jieba.lcut(token) if seg.strip())
            else:
                terms.append(token)
        return terms

    for match in _TERM_RE.finditer(source.lower()):
        token = match.group(0)
        if "\u4e00" <= token[0] <= "\u9fff":
            if len(token) <= 6:
                terms.append(token)
            if len(token) > 2:
                terms.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            terms.append(token)
    return terms


class EvidenceRetriever:
    """Rank chunks once, then retrieve Top-K evidence for many fields."""

    def __init__(self, chunks: list[dict[str, Any]]):
        self._chunks = [chunk for chunk in chunks if str(chunk.get("content") or "").strip()]
        self._lengths: list[int] = []
        document_frequency: Counter[str] = Counter()
        self._postings: dict[str, dict[int, int]] = {}

        for index, chunk in enumerate(self._chunks):
            searchable = f"{chunk.get('section_title') or ''}\n{chunk.get('content') or ''}"
            counts = Counter(_terms(searchable))
            length = max(1, sum(counts.values()))
            self._lengths.append(length)
            document_frequency.update(counts.keys())
            for term, frequency in counts.items():
                self._postings.setdefault(term, {})[index] = frequency

        self._document_frequency = document_frequency
        self._average_length = (
            sum(self._lengths) / len(self._lengths) if self._lengths else 1.0
        )

    def retrieve(self, field: FieldQuery, top_k: int = 3) -> list[EvidenceChunk]:
        if not self._chunks or top_k <= 0:
            return []
        query_terms = Counter(_terms(field.query))
        label = _SPACE_RE.sub("", field.label.lower())
        total = len(self._chunks)

        scores: dict[int, float] = {}
        for term, query_weight in query_terms.items():
            postings = self._postings.get(term)
            if not postings:
                continue
            df = self._document_frequency.get(term, 0)
            inverse_frequency = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
            for index, frequency in postings.items():
                length = self._lengths[index]
                denominator = frequency + 1.2 * (
                    0.25 + 0.75 * length / self._average_length
                )
                scores[index] = scores.get(index, 0.0) + (
                    query_weight * inverse_frequency * frequency * 2.2 / denominator
                )

        ranked: list[tuple[float, int]] = []
        for index, score in scores.items():
            content = str(self._chunks[index].get("content") or "").lower()
            section_title = str(self._chunks[index].get("section_title") or "").lower()
            if label:
                if label in _SPACE_RE.sub("", section_title):
                    score += 12.0
                if label in _SPACE_RE.sub("", content):
                    score += 6.0
            if score > 0:
                ranked.append((score, index))

        ranked.sort(
            key=lambda item: (
                -item[0],
                int(self._chunks[item[1]].get("page_no") or 0),
                int(self._chunks[item[1]].get("chunk_index") or 0),
            )
        )

        results: list[EvidenceChunk] = []
        fingerprints: set[str] = set()
        for score, index in ranked:
            chunk = self._chunks[index]
            content = str(chunk.get("content") or "").strip()
            fingerprint = _SPACE_RE.sub("", content[:180]).lower()
            if fingerprint in fingerprints:
                continue
            fingerprints.add(fingerprint)
            results.append(
                EvidenceChunk(
                    content=content,
                    page_no=int(chunk.get("page_no") or 0),
                    section_title=str(chunk.get("section_title") or "").strip(),
                    chunk_index=int(chunk.get("chunk_index") or 0),
                    score=score,
                )
            )
            if len(results) >= top_k:
                break
        return results


def build_evidence_text(
    fields: list[FieldQuery],
    evidence: dict[str, list[EvidenceChunk]],
    max_chars: int,
) -> str:
    """Render field-scoped evidence while enforcing a total prompt budget.

    Content fields get a larger share than short property fields so long
    sections (indications, dosage, clinical meaning) are not truncated mid-way.
    """
    if not fields:
        return ""
    total_budget = max(1000, max_chars)
    weight_sum = sum(3 if field.kind == "content" else 1 for field in fields) or 1
    parts: list[str] = []

    for field in fields:
        matches = evidence.get(field.field_id) or []
        header = f"【目标字段 {field.field_id}｜{field.label}】"
        if not matches:
            parts.append(header + "\n未检索到直接相关原文；该字段请返回空字符串。")
            continue
        weight = 3 if field.kind == "content" else 1
        field_budget = max(300, int(total_budget * weight / weight_sum))
        chunk_budget = max(240, (field_budget - len(header)) // len(matches))
        if field.kind == "content":
            chunk_budget = min(2200, max(chunk_budget, 700))
        rendered = [header]
        for position, chunk in enumerate(matches, start=1):
            location = f"候选{position}｜页码{chunk.page_no or '未知'}"
            if chunk.section_title:
                location += f"｜章节{chunk.section_title}"
            rendered.append(f"[{location}]\n{chunk.content[:chunk_budget]}")
        parts.append("\n".join(rendered))

    return "\n\n".join(parts)[:total_budget]
