"""Post-mortem: did P1 span alignment cause the 10-minute tail of job_8e0232140ae7?"""

import json
import sqlite3
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

conn = sqlite3.connect("data/sqlite/zoe_cdss_knowledge.db")
conn.row_factory = sqlite3.Row

DOC_ID = "doc_34ca5d59134c"
TEMPLATE_ID = "786d47f4-4471-4037-abd3-4207fff9bfd4"

rows = conn.execute(
    "SELECT id, title, quality_score, content_json FROM knowledge_items "
    "WHERE doc_id=? AND template_id=?",
    (DOC_ID, TEMPLATE_ID),
).fetchall()
print(f"persisted items: {len(rows)}")

span_status: dict[str, int] = {}
span_total = prop_total = 0
values_sample: list[tuple[str, str]] = []
for row in rows:
    cj = json.loads(row["content_json"])
    props = cj.get("properties") or {}
    spans = cj.get("evidence_spans") or {}
    prop_total += len([v for v in props.values() if str(v or "").strip()])
    span_total += len(spans)
    for s in spans.values():
        span_status[s["status"]] = span_status.get(s["status"], 0) + 1
    for pid, val in list(props.items())[:2]:
        if val:
            values_sample.append((pid, str(val)))

print(f"props filled: {prop_total}, spans stored: {span_total}, statuses: {span_status}")

# Offline cost measurement on the real chunks + real values.
from app.core.config import get_settings
from app.services.evidence_aligner import EvidenceAligner

chunks = [
    {"chunk_index": r[0], "page_no": r[1], "section_title": r[2] or "", "content": r[3]}
    for r in conn.execute(
        "SELECT chunk_index, page_no, section_title, content FROM chunks "
        "WHERE doc_id=? ORDER BY chunk_index",
        (DOC_ID,),
    ).fetchall()
]
print(f"chunks: {len(chunks)}")

aligner = EvidenceAligner(chunks, threshold=get_settings().llm_evidence_span_threshold)
t0 = time.perf_counter()
hits = misses = 0
for pid, val in values_sample[:40]:
    match = aligner.locate(val)
    if match:
        hits += 1
    else:
        misses += 1
elapsed = time.perf_counter() - t0
n = max(1, len(values_sample[:40]))
print(
    f"sample={min(40, len(values_sample))} values -> hits={hits} misses={misses} "
    f"avg={elapsed / n * 1000:.1f}ms/value total={elapsed:.2f}s"
)
print(
    f"projected for {prop_total} props: {elapsed / n * prop_total:.0f}s "
    f"(worst-case if all miss/fuzzy)"
)
