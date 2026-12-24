"""CPU-only document parser evaluation & benchmark script.

Usage (from backend/):
    .venv/Scripts/python.exe scripts/eval_parser.py [path_or_dir ...]

Defaults to evaluating all PDF/DOCX files under `backend/data/uploads/`.
Reports latency, parser engine, page coverage, quality score, table recovery
stats, TOC extraction, cross-page merges, and chunk statistics.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService


def evaluate_file(file_path: Path, settings: Settings) -> dict[str, Any]:
    router = ParseRouter(settings)
    chunker = ChunkService(settings)

    t0 = time.perf_counter()
    try:
        parsed = router.parse(file_path)
        parse_s = round(time.perf_counter() - t0, 2)
    except Exception as exc:
        return {
            "file": file_path.name,
            "ok": False,
            "error": str(exc),
            "parse_seconds": round(time.perf_counter() - t0, 2),
        }

    t1 = time.perf_counter()
    chunks = chunker.build_chunks(parsed, doc_title=file_path.stem)
    chunk_s = round(time.perf_counter() - t1, 2)

    q = parsed.get("quality") or {}
    meta = parsed.get("metadata") or {}
    pp = meta.get("postprocess") or {}
    blocks = parsed.get("blocks") or []
    headings = [b for b in blocks if b.get("type") == "heading"]
    tables = [b for b in blocks if b.get("type") == "table"]
    table_chunks = [c for c in chunks if c.content_type == "table"]
    split_table_chunks = [c for c in table_chunks if c.metadata.get("table_parts_total")]

    return {
        "file": file_path.name,
        "ok": True,
        "engine": meta.get("parser"),
        "parse_seconds": parse_s,
        "chunk_seconds": chunk_s,
        "pages": q.get("source_page_count"),
        "coverage": q.get("coverage_ratio"),
        "score": q.get("score"),
        "score_kind": q.get("score_kind", "readability_not_accuracy"),
        "extraction_blocked": q.get("extraction_blocked", False),
        "blocking_reasons": q.get("blocking_reasons") or [],
        "issues": q.get("issues") or [],
        "garbled_ratio": q.get("garbled_ratio"),
        "chars": q.get("char_count"),
        "headings": len(headings),
        "tables": len(tables),
        "flat_tables": q.get("flat_table_count"),
        "toc_entries": pp.get("toc_entries", 0),
        "toc_updated": pp.get("toc_updated", 0),
        "merged_tables": pp.get("merged_tables", 0),
        "stitched_paragraphs": pp.get("stitched_paragraphs", 0),
        "chunks": len(chunks),
        "table_chunks": len(table_chunks),
        "split_table_chunks": len(split_table_chunks),
        "dropped_pages": q.get("dropped_pages") or [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark local CPU document parser.")
    parser.add_argument("targets", nargs="*", help="Files or directories to evaluate")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    parser.add_argument("--no-cache", action="store_true", help="Use isolated temp cache dir")
    parser.add_argument("--require-extractable", action="store_true", help="Exit nonzero if source issues block extraction")
    args = parser.parse_args()

    targets = [Path(t) for t in args.targets] if args.targets else [BACKEND_DIR / "data" / "uploads"]
    files: list[Path] = []
    for target in targets:
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            for ext in ("*.pdf", "*.docx", "*.md", "*.txt"):
                files.extend(sorted(target.glob(ext)))

    if not files:
        print("No sample documents found.")
        return 0

    with tempfile.TemporaryDirectory(prefix="eval-parser-") as tmp:
        settings = Settings()
        if args.no_cache:
            settings.parsed_dir = Path(tmp) / "parsed"
            settings.parsed_dir.mkdir(parents=True, exist_ok=True)
        reports = [evaluate_file(f, settings) for f in files]

    passed = all(
        r["ok"] and (not args.require_extractable or not r.get("extraction_blocked"))
        for r in reports
    )
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return 0 if passed else 1

    header = (
        f"{'File':<26} {'OK':<4} {'Engine':<10} {'Time':>6} {'Pages':>5} "
        f"{'Score':>5} {'Tbl':>4} {'Flat':>4} {'xTbl':>4} {'xPar':>4} {'TOC':>4} {'Chunks':>6}"
    )
    print(header)
    print("-" * len(header))
    for r in reports:
        if not r["ok"]:
            print(f"{r['file']:<26} FAIL {'-':<10} {r['parse_seconds']:>5.1f}s  err={r['error'][:60]}")
            continue
        print(
            f"{r['file']:<26} {'OK':<4} {str(r['engine']):<10} {r['parse_seconds']:>5.1f}s "
            f"{str(r['pages']):>5} {r['score']:>5.2f} {r['tables']:>4} {r['flat_tables']:>4} "
            f"{r['merged_tables']:>4} {r['stitched_paragraphs']:>4} {r['toc_entries']:>4} {r['chunks']:>6}"
        )
        if r.get("extraction_blocked"):
            print("  暂不可抽取：" + "；".join(r["blocking_reasons"]))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
