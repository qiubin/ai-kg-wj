"""Reparse real PDFs into an isolated directory and audit data and chunks.

Run from backend: .venv/Scripts/python.exe scripts/validate_parse_data.py --llm
Metrics are diagnostics, not a claim of clinical/content accuracy.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys
import time

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import fitz
from app.clients.parser_client import ParserClient
from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database
from app.parsing.base import normalize_noise
from app.services.chunk_service import ChunkService
from app.services.structure_service import StructureService
from app.services.sys_config_service import SysConfigService
from app.services.table_recovery_service import TableRecoveryService


def compact(text):
    return re.sub(r"\s+", "", normalize_noise(text))


def audit(parsed, chunks, path):
    blocks = parsed.get("blocks") or []
    tables = [b for b in blocks if b.get("type") == "table"]
    by_id = {}
    for c in chunks:
        if c.content_type == "table" or c.metadata.get("suspected_diagram"):
            by_id.setdefault(c.metadata.get("block_id"), []).append(c)
    missing_rows, candidates, oversized, missing_evidence = [], [], [], []
    for block in tables:
        parts = by_id.get(block["id"], [])
        content = "\n".join(c.content for c in parts)
        for source in block.get("metadata", {}).get("source_regions") or []:
            if compact(source["text"]) not in compact(content):
                missing_evidence.append({"block_id": block["id"], "page": source["page_no"]})
        if block.get("metadata", {}).get("suspected_diagram"):
            continue  # no row/column claim for diagram fragments
        for index, row in enumerate(block.get("table") or []):
            # Includes cell boundaries: digits surviving somewhere is not enough.
            row_text = "\t".join(str(c) for c in row)
            if row_text.strip() and row_text not in content:
                missing_rows.append({"block_id": block["id"], "page": block["page_no"], "row": index, "text": row_text[:240]})
        if block.get("metadata", {}).get("table_recovery_candidate"):
            candidates.append({"block_id": block["id"], "page": block["page_no"]})
    for i, c in enumerate(chunks):
        if c.metadata.get("oversized_row_group"):
            oversized.append(i)
    ids = [b.get("id") for b in blocks]
    joined = compact("\n".join(c.content for c in chunks))
    absent = []
    for b in blocks:
        if b.get("type") != "table" and len(compact(b.get("text") or "")) >= 20:
            text = compact(b["text"])
            # Check overlapping windows because normal chunk overlap repeats text.
            windows = [text[i:i + 20] for i in range(0, len(text) - 19, 10)]
            missing = [w for w in windows if w not in joined]
            if missing:
                absent.append({"id": b["id"], "page": b["page_no"], "text": b["text"][:160],
                               "missing_windows": len(missing)})
    source = []
    archive = parsed.get("source_pdf") or {}
    archived_pages = archive.get("pages") or []
    archive_errors = []
    with path.open("rb") as stream:
        if archive.get("sha256") != hashlib.file_digest(stream, "sha256").hexdigest():
            archive_errors.append("file digest mismatch")
    with fitz.open(path) as doc:
        if len(archived_pages) != len(doc):
            archive_errors.append("page count mismatch")
        for p in doc:
            original_blocks = [{"text": b[4], "bbox": list(b[:4])} for b in p.get_text("blocks") if b[6] == 0]
            original_images = [list(image["bbox"]) for image in p.get_image_info()]
            expected = {"page_no": p.number + 1, "text_blocks": original_blocks, "image_boxes": original_images}
            if p.number >= len(archived_pages) or any(archived_pages[p.number].get(key) != value for key, value in expected.items()):
                archive_errors.append(f"page {p.number + 1} source evidence mismatch")
            source.extend(line for line in p.get_text().splitlines() if len(compact(line)) >= 12)
    parsed_text = compact(parsed.get("text") or "")
    missing_lines = [s for s in source if compact(s) not in parsed_text]
    return {"quality": parsed.get("quality"), "postprocess": parsed.get("metadata", {}).get("postprocess"),
            "source_archive_errors": archive_errors,
            "cell_repairs": [item for b in tables for item in b.get("metadata", {}).get("cell_repairs", [])],
            "chunk_count": len(chunks), "table_chunks": sum(c.content_type == "table" for c in chunks),
            "chunk_lengths": {"min": min((len(c.content) for c in chunks), default=0),
                              "max": max((len(c.content) for c in chunks), default=0)},
            "duplicate_block_ids": [i for i, n in Counter(ids).items() if n > 1],
            "table_rows_missing_from_chunks": missing_rows, "model_candidates": candidates,
            "source_evidence_missing_from_chunks": missing_evidence,
            "oversized_row_groups": oversized,
            "blocks_not_fully_retained_in_chunks": absent,
            "source_text_lines_checked": len(source), "source_text_lines_unmatched": len(missing_lines),
            "source_text_lines_unmatched_examples": missing_lines[:25],
            "note": "未匹配项包括页眉、参考文献、重排或规范化差异，需检查，不能当作准确率。"}


async def main(args):
    root = args.output_dir or BACKEND / ".tmp" / "parse-validation" / "after"
    root.mkdir(parents=True, exist_ok=True)
    original = Settings()
    settings = original.model_copy(update={"parsed_dir": root / "parsed"})
    llm = LLMClient(original, SysConfigService(Database(original.sqlite_path))) if args.llm else None
    results = []
    for path in sorted((BACKEND / "data" / "uploads").glob("*.pdf")):
        if args.only and path.stem not in args.only:
            continue
        started = time.perf_counter()
        print("START", path.name, flush=True)
        try:
            parsed = await asyncio.wait_for(ParserClient(settings).parse(path), settings.parser_local_timeout_seconds)
            headings = None
            if llm:
                await TableRecoveryService(settings, llm).recover(parsed)
                headings = await StructureService(settings, llm).confirm_headings(parsed)
            else:
                disabled = settings.model_copy(update={"parser_table_recovery_enabled": False})
                await TableRecoveryService(disabled, None).recover(parsed)
            chunks = ChunkService(settings).build_chunks(parsed, path.stem, headings)
            report = audit(parsed, chunks, path)
            report.update(file=path.name, elapsed_seconds=round(time.perf_counter() - started, 2))
            (root / f"{path.stem}.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            (root / f"{path.stem}-chunks.json").write_text(json.dumps([asdict(c) for c in chunks], ensure_ascii=False, indent=2), encoding="utf-8")
            print("DONE", path.name, "chunks", len(chunks), "missing_table_rows", len(report["table_rows_missing_from_chunks"]), flush=True)
        except Exception as exc:
            report = {"file": path.name, "error": str(exc)}
            print("FAILED", path.name, str(exc), flush=True)
        results.append(report)
        (root / "report.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    failures = ("error", "source_archive_errors", "table_rows_missing_from_chunks",
                "duplicate_block_ids", "source_evidence_missing_from_chunks")
    return int(not results or any(r.get(key) for r in results for key in failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--output-dir", type=Path)
    raise SystemExit(asyncio.run(main(parser.parse_args())))
