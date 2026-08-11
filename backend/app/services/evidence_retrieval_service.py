"""Fast local evidence retrieval for schema-driven document extraction.

The retriever intentionally uses no LLM and no embedding API.  It ranks the
already parsed document chunks with BM25-style lexical scoring plus exact
field-label and section-title boosts.  Each template field therefore sends
only a few focused source chunks to the extraction model.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Any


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
    """Tokenize English words and Chinese character n-grams without jieba."""
    terms: list[str] = []
    for match in _TERM_RE.finditer((text or "").lower()):
        token = match.group(0)
        if "\u4e00" <= token[0] <= "\u9fff":
            if len(token) <= 6:
                terms.append(token)
            if len(token) == 1:
                terms.append(token)
            else:
                terms.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            terms.append(token)
    return terms


class EvidenceRetriever:
    """Rank chunks once, then retrieve Top-K evidence for many fields."""

    def __init__(self, chunks: list[dict[str, Any]]):
        self._chunks = [chunk for chunk in chunks if str(chunk.get("content") or "").strip()]
        self._term_counts: list[Counter[str]] = []
        self._lengths: list[int] = []
        document_frequency: Counter[str] = Counter()

        for chunk in self._chunks:
            searchable = f"{chunk.get('section_title') or ''}\n{chunk.get('content') or ''}"
            counts = Counter(_terms(searchable))
            self._term_counts.append(counts)
            length = max(1, sum(counts.values()))
            self._lengths.append(length)
            document_frequency.update(counts.keys())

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
        ranked: list[tuple[float, int]] = []

        for index, chunk in enumerate(self._chunks):
            counts = self._term_counts[index]
            length = self._lengths[index]
            score = 0.0
            for term, query_weight in query_terms.items():
                frequency = counts.get(term, 0)
                if not frequency:
                    continue
                df = self._document_frequency.get(term, 0)
                inverse_frequency = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
                denominator = frequency + 1.2 * (
                    0.25 + 0.75 * length / self._average_length
                )
                score += query_weight * inverse_frequency * frequency * 2.2 / denominator

            content = str(chunk.get("content") or "").lower()
            section_title = str(chunk.get("section_title") or "").lower()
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
    """Render field-scoped evidence while enforcing a total prompt budget."""
    if not fields:
        return ""
    total_budget = max(1000, max_chars)
    field_budget = max(800, total_budget // len(fields))
    parts: list[str] = []

    for field in fields:
        matches = evidence.get(field.field_id) or []
        header = f"【目标字段 {field.field_id}｜{field.label}】"
        if not matches:
            parts.append(header + "\n未检索到直接相关原文；该字段请返回空字符串。")
            continue
        chunk_budget = max(300, (field_budget - len(header)) // len(matches))
        rendered = [header]
        for position, chunk in enumerate(matches, start=1):
            location = f"候选{position}｜页码{chunk.page_no or '未知'}"
            if chunk.section_title:
                location += f"｜章节{chunk.section_title}"
            rendered.append(f"[{location}]\n{chunk.content[:chunk_budget]}")
        parts.append("\n".join(rendered))

    return "\n\n".join(parts)[:total_budget]
