"""End-to-end extraction A/B on the real LLM API.

Baseline (all new features off) vs improved pipeline (P1 grounding +
P2 second pass + P5 checkpoints) on the hypertension guideline document
with the disease-knowledge template. Runs against a COPY of the local DB so
the production database is untouched.

Usage (from backend/):
    .venv\\Scripts\\python.exe scripts\\bench_extract_ab.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

DOC_ID = "doc_818ddaee8b5e"
# 通用知识模板: 3 props + 13 catalog sections, NO item_key -> exercises the
# document-level field-group path where P2/P5 live.
TEMPLATE_ID = "9c27175a-4b10-4551-bf70-5cfdd0cd46f9"


def prepare_db_copy(tmp: Path) -> Path:
    src = BACKEND_DIR / "data" / "sqlite" / "zoe_cdss_knowledge.db"
    dst = tmp / "ab_bench.db"
    shutil.copy2(src, dst)
    return dst


async def run_once(label: str, db_path: Path, *, second_pass: bool,
                   checkpoint: bool, spans: bool) -> dict | None:
    from app.core.config import get_settings
    from app.db.database import Database
    from app.services.knowledge_center_service import KnowledgeCenterService

    settings = get_settings()
    settings.sqlite_path = db_path
    settings.llm_second_pass_enabled = second_pass
    settings.llm_group_checkpoint_enabled = checkpoint
    settings.llm_evidence_spans_enabled = spans
    settings.llm_model_light = ""  # keep query expansion out of the comparison
    # The generic template's 6-section groups can exceed the output budget
    # (provider truncates even at 4096); shrink groups to 4 fields and raise
    # the budget to 6144 identically for BOTH configs so the A/B measures the
    # pipeline features, not provider truncation flakiness.
    settings.llm_extract_max_tokens = 6144
    settings.llm_retrieval_group_fields = 4

    # Fair race: each run starts with an empty extraction cache AND its own
    # database copy, so a skipped/failed persist can never leak the other
    # configuration's rows into this run's readback.
    import sqlite3 as _sq

    with _sq.connect(db_path) as conn:
        conn.execute("DELETE FROM extraction_cache")
        conn.execute("DELETE FROM knowledge_items WHERE doc_id = ?", (DOC_ID,))
        conn.commit()

    db = Database(settings.sqlite_path)
    service = KnowledgeCenterService(db, settings)

    stats = {"calls": 0, "prompt_chars": 0, "llm_seconds": 0.0}
    original_chat = service.llm._chat

    async def spy(user: str, system: str = "", **kwargs):
        started = time.perf_counter()
        try:
            return await original_chat(user, system=system, **kwargs)
        finally:
            stats["calls"] += 1
            stats["prompt_chars"] += len(user)
            stats["llm_seconds"] += time.perf_counter() - started

    service.llm._chat = spy  # type: ignore[method-assign]

    wall_started = time.perf_counter()
    result = await service.extract_document(
        doc_id=DOC_ID,
        knowledge_template_id=TEMPLATE_ID,
        graph_template_id=None,
        knowledge_type="9999",
    )
    wall = time.perf_counter() - wall_started

    with db.connect() as conn:
        row = conn.execute(
            "SELECT content_json, quality_score FROM knowledge_items "
            "WHERE doc_id = ? AND template_id = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (DOC_ID, TEMPLATE_ID),
        ).fetchone()
    content_json = json.loads(row["content_json"]) if row else {}
    props = content_json.get("properties") or {}
    content = content_json.get("content") or {}
    spans_map = content_json.get("evidence_spans") or {}

    prop_total = len(props)
    prop_filled = len([v for v in props.values() if str(v or "").strip()])
    section_total = len(content)
    section_filled = len([v for v in content.values() if str(v or "").strip()])
    status_counts: dict[str, int] = {}
    for span in spans_map.values():
        status_counts[span["status"]] = status_counts.get(span["status"], 0) + 1

    summary = {
        "label": label,
        "status": result.get("status"),
        "wall_s": round(wall, 1),
        "llm_calls": stats["calls"],
        "llm_time_s": round(stats["llm_seconds"], 1),
        "prompt_chars": stats["prompt_chars"],
        "props": f"{prop_filled}/{prop_total}",
        "sections": f"{section_filled}/{section_total}",
        "quality_score": row["quality_score"] if row else None,
        "spans": f"{len(spans_map)}/{prop_filled}",
        "span_status": status_counts,
    }
    print(f"[BENCH] {json.dumps(summary, ensure_ascii=False)}", flush=True)
    return summary


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ab-bench-", ignore_cleanup_errors=True) as tmp:
        results: list[dict | None] = []
        for label, flags in (
            ("baseline(old)", dict(second_pass=False, checkpoint=False, spans=False)),
            ("improved(new)", dict(second_pass=True, checkpoint=True, spans=True)),
        ):
            # Independent DB copy per attempt; up to 3 attempts to smooth out
            # provider-side truncation flakiness (finish_reason=length).
            summary = None
            for attempt in range(1, 4):
                db_path = Path(tmp) / f"{label.split('(')[0]}_{attempt}.db"
                import shutil as _shutil

                _shutil.copy2(
                    BACKEND_DIR / "data" / "sqlite" / "zoe_cdss_knowledge.db", db_path
                )
                print(f"[BENCH] {label} attempt {attempt} db -> {db_path}", flush=True)
                try:
                    summary = await run_once(label, db_path, **flags)
                    break
                except Exception as exc:
                    print(f"[BENCH] {label} attempt {attempt} FAILED: {exc}", flush=True)
            results.append(summary)

        baseline, improved = results
        if baseline and improved:
            print("=" * 72)
            print(f"{'metric':<16}{'baseline':>16}{'improved':>16}")
            rows = [
                ("wall_s", baseline["wall_s"], improved["wall_s"]),
                ("llm_calls", baseline["llm_calls"], improved["llm_calls"]),
                ("llm_time_s", baseline["llm_time_s"], improved["llm_time_s"]),
                ("prompt_chars", baseline["prompt_chars"], improved["prompt_chars"]),
                ("props filled", baseline["props"], improved["props"]),
                ("sections", baseline["sections"], improved["sections"]),
                ("quality_score", baseline["quality_score"], improved["quality_score"]),
                ("grounded spans", "-", improved["spans"]),
                ("span_status", "-", improved["span_status"]),
            ]
            for name, a, b in rows:
                print(f"{name:<16}{str(a):>16}{str(b):>16}")


if __name__ == "__main__":
    asyncio.run(main())
