"""Read-only, source-document lookup for graph-node review."""

from __future__ import annotations

import re
from sqlite3 import Connection
from typing import Any

from app.db.database import Database

_MAX_TERMS = 12
_MAX_CANDIDATES = 6
_MAX_DISTANCE = 350


def _key(text: str) -> str:
    return "".join(text.split()).casefold()


def _terms(values: list[Any]) -> list[str]:
    result: dict[str, str] = {}
    for value in values:
        if not isinstance(value, str):
            continue
        term = value.strip()
        key = _key(term)
        if 2 <= len(key) <= 100:
            result.setdefault(key, term)
    return list(result.values())[:_MAX_TERMS]


def _names(db: Database, conn: Connection, entity: dict[str, Any], evidence: Any) -> list[str]:
    aliases = evidence.get("aliases") if isinstance(evidence, dict) else None
    names = _terms([entity["name"], *(aliases if isinstance(aliases, list) else [])])
    if str(entity["label"]).lower() != "disease":
        return names
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'nlp_lexicon_terms'").fetchone():
        return names

    code = entity["dict_term_code"] or entity["code"] or ""
    rows = conn.execute(
        "SELECT term, synonyms_json FROM nlp_lexicon_terms "
        "WHERE category = 'disease' AND (term = ? OR (code <> '' AND code = ?)) ORDER BY id",
        (entity["name"], code),
    )
    primary_key = _key(entity["name"])
    for row in rows:
        synonyms = db.json_loads(row["synonyms_json"], [])
        dictionary_names = [row["term"], *(synonyms if isinstance(synonyms, list) else [])]
        # A code alone can link a broader diagnosis. Require a matching name as well.
        if primary_key in {_key(name) for name in _terms(dictionary_names)}:
            names.extend(dictionary_names)
    return _terms(names)


def review_lookup_terms(
    db: Database, conn: Connection, node: dict[str, Any], evidence: Any,
) -> tuple[str, list[str], list[str]]:
    """Return scope, disease names, and node names for same-document search."""
    node_names = _names(db, conn, node, evidence)
    if str(node["label"]).lower() == "disease":
        return "disease", node_names, node_names
    linked = conn.execute(
        """
        SELECT DISTINCT d.id, d.name, d.label, d.code, d.dict_term_code, d.evidence_json
        FROM kg_relationships r JOIN kg_nodes d
          ON d.id = CASE WHEN r.start_node_id = ? THEN r.end_node_id ELSE r.start_node_id END
        WHERE (r.start_node_id = ? OR r.end_node_id = ?)
          AND lower(d.label) = 'disease'
          AND r.status IN ('active', 'pending') AND d.status IN ('active', 'pending')
        ORDER BY d.name, d.id LIMIT 4
        """,
        (node["id"], node["id"], node["id"]),
    ).fetchall()
    diseases = _terms([
        name for row in linked
        for name in _names(db, conn, dict(row), db.json_loads(row["evidence_json"], {}))
    ])
    return ("disease" if diseases else "node"), diseases, node_names


def _patterns(terms: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    patterns = []
    for term in terms:
        compact = "".join(term.split())
        pattern = r"\s*".join(map(re.escape, compact))
        if compact[0].isascii() and compact[0].isalnum():
            pattern = r"(?<![A-Za-z0-9])" + pattern
        if compact[-1].isascii() and compact[-1].isalnum():
            pattern += r"(?![A-Za-z0-9])"
        patterns.append((term, re.compile(pattern, re.IGNORECASE)))
    return patterns


def search_review_sources(
    chunks: list[dict[str, Any]],
    disease_names: list[str],
    node_names: list[str],
    *,
    disease_node: bool,
) -> list[dict[str, Any]]:
    node_patterns = _patterns(node_names)
    disease_patterns = _patterns(disease_names) if not disease_node else []
    ranked = []
    for chunk in chunks:
        content = chunk["content"]
        section = chunk["section_title"] or ""
        disease_in_heading = next((term for term, pattern in disease_patterns if pattern.search(section)), "")
        disease_hits = [(term, match) for term, pattern in disease_patterns for match in pattern.finditer(content)]
        best = None
        for order, (term, pattern) in enumerate(node_patterns):
            for match in pattern.finditer(content):
                nearby = next((
                    (disease, hit) for disease, hit in disease_hits
                    if hit.start() <= match.end() + _MAX_DISTANCE and hit.end() >= match.start() - _MAX_DISTANCE
                ), None)
                if disease_patterns and not (nearby or disease_in_heading):
                    continue
                score = (bool(nearby), -order, bool(pattern.search(section)), -match.start())
                if best is None or score > best[0]:
                    best = (score, term, match, nearby)
        if best is None:
            continue
        score, term, match, nearby = best
        left = min(match.start(), nearby[1].start()) if nearby else match.start()
        right = max(match.end(), nearby[1].end()) if nearby else match.end()
        quote = content[max(0, left - 140):right + 190].strip()
        doc_id = str(chunk.get("doc_id") or "")
        primary_doc_id = str(chunks[0].get("doc_id") or "") if chunks else ""
        source_id = (
            f"{doc_id}:chunk-{chunk['chunk_index']}"
            if doc_id and primary_doc_id and doc_id != primary_doc_id
            else f"chunk-{chunk['chunk_index']}"
        )
        ranked.append((score, {
            "source_id": source_id,
            "doc_id": doc_id,
            "field": "病种回查" if disease_names else "节点回查",
            "matched_term": nearby[0] if nearby else disease_in_heading or term,
            "quote": quote,
            "chunk_index": chunk["chunk_index"],
            "page_no": chunk["page_no"],
            "section_title": chunk["section_title"],
        }))

    candidates = []
    seen = set()
    for _, candidate in sorted(ranked, key=lambda item: item[0], reverse=True):
        key = _key(candidate["quote"])
        if key in seen:
            continue
        seen.add(key)
        candidates.append(candidate)
        if len(candidates) == _MAX_CANDIDATES:
            break
    return candidates
