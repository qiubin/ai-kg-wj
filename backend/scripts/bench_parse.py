"""Parse pipeline benchmark: P3 table-page probe + P4 shared converter.

Measures, on a real PDF:
  A. probe cost with/without vector-drawing (table) detection
  B. routing decision (fitz fast path vs docling)
  C. Docling converter cold build vs warm reuse (the P4 saving per parse)
  D. end-to-end router.parse: first run (cold pool = old behaviour) vs
     subsequent runs (warm pool = new steady state), parse cache cleared
     between runs so only engine work is measured

Usage (from backend/):
    .venv\\Scripts\\python.exe scripts\\bench_parse.py [path-to-pdf]
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent

# Offline HF cache baked next to the project (163 MB ONNX layout model).
hf_cache = ROOT_DIR / "hf_cache"
if hf_cache.exists():
    import os

    os.environ.setdefault("HF_HOME", str(hf_cache))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.parsing import docling_engine as de  # noqa: E402
from app.parsing.cache import ParseCache  # noqa: E402
from app.parsing.docling_engine import DoclingEngine  # noqa: E402
from app.parsing.router import ParseRouter  # noqa: E402


def fmt(seconds: float) -> str:
    return f"{seconds:6.2f}s"


def make_synthetic_pdfs(tmp: Path) -> dict[str, Path]:
    """Text-only and table-dense single-page PDFs for routing checks."""
    import fitz

    text_pdf = tmp / "text_only.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Hypertension guideline overview", fontsize=14)
    for i in range(12):
        page.insert_text((72, 110 + i * 18), f"Paragraph line {i} with clinical content.")
    doc.save(str(text_pdf))
    doc.close()

    table_pdf = tmp / "table_dense.pdf"
    doc = fitz.open()
    page = doc.new_page()
    rows, cols = 10, 5
    x0, y0, dx, dy = 60, 80, 90, 26
    for r in range(rows + 1):
        page.draw_line((x0, y0 + r * dy), (x0 + cols * dx, y0 + r * dy))
    for c in range(cols + 1):
        page.draw_line((x0 + c * dx, y0), (x0 + c * dx, y0 + rows * dy))
    for r in range(rows):
        for c in range(cols):
            page.insert_text((x0 + c * dx + 4, y0 + r * dy + dy - 8), f"c{r}{c}", fontsize=9)
    doc.save(str(table_pdf))
    doc.close()

    return {"text": text_pdf, "table": table_pdf}


def main() -> None:
    settings = get_settings()
    pdf_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    real_pdf = pdf_arg or next(
        (p for p in (settings.upload_dir).glob("*.pdf")), None
    )

    print("=" * 68)
    print("A/B. PROBE + ROUTING (P3)")
    print("=" * 68)

    if real_pdf and real_pdf.exists():
        router = ParseRouter(settings)
        # Detection off vs on: isolates get_drawings() overhead.
        settings.parser_table_page_detection = False
        t0 = time.perf_counter()
        plain = router._probe_text_layer(real_pdf)
        t_plain = time.perf_counter() - t0

        settings.parser_table_page_detection = True
        t0 = time.perf_counter()
        probe = router._probe_text_layer(real_pdf)
        t_probe = time.perf_counter() - t0

        engine = router._route(real_pdf, "application/pdf")
        print(f"pdf                : {real_pdf.name}")
        print(f"pages              : {probe['page_count']}")
        print(f"chars/page         : {probe['chars_per_page']}")
        print(f"is_text_layer      : {probe['is_text_layer']}")
        print(f"table_like_pages   : {probe['table_like_pages']}")
        print(f"probe w/o tables   : {fmt(t_plain)}")
        print(f"probe with tables  : {fmt(t_probe)}  (overhead {t_probe - t_plain:+.3f}s)")
        print(f"routed engine      : {engine.name}")
    else:
        print("no real PDF found; skipping real-file probe")

    synthetic = make_synthetic_pdfs(Path(tempfile.mkdtemp(prefix="bench-synth-")))
    router = ParseRouter(settings)
    for label, path in synthetic.items():
        probe = router._probe_text_layer(path)
        engine = router._route(path, "application/pdf")
        print(
            f"synthetic {label:<5}  : tables={len(probe['table_like_pages'])}p "
            f"text_layer={probe['is_text_layer']} -> {engine.name}"
        )

    if not (real_pdf and real_pdf.exists()):
        return

    print("=" * 68)
    print("C/D. DOCLING CONVERTER COLD vs WARM (P4)")
    print("=" * 68)

    def clear_parse_cache() -> None:
        cache_dir = settings.parsed_dir / "cache"
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)
        ParseCache(cache_dir)  # recreate empty

    mime = "application/pdf"
    timings: list[dict] = []
    for attempt in range(3):
        clear_parse_cache()
        if attempt == 0:
            # Old behaviour: every parse built a fresh converter.
            de._SHARED_CONVERTERS.clear()
            note = "cold pool (converter init included)"
        else:
            note = "warm pool (shared converter)"
        router = ParseRouter(settings)
        t0 = time.perf_counter()
        result = router.parse(real_pdf, mime)
        elapsed = time.perf_counter() - t0
        meta = result.get("metadata") or {}
        timings.append({"run": attempt, "elapsed": elapsed, "note": note,
                        "parser": meta.get("parser"), "blocks": len(result.get("blocks") or [])})
        print(f"run {attempt} [{note}] : {fmt(elapsed)}  "
              f"parser={meta.get('parser')} blocks={len(result.get('blocks') or [])}")

    if len(timings) >= 2 and timings[0]["elapsed"] > 0:
        saved = timings[0]["elapsed"] - min(t["elapsed"] for t in timings[1:])
        print("-" * 68)
        print(f"per-parse saving once the converter is resident: {fmt(max(0.0, saved))}")

    # Direct converter-build measurement for reference.
    from docling.document_converter import DocumentConverter

    t0 = time.perf_counter()
    DoclingEngine._build_converter(DocumentConverter, False, 300)
    build_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    de._shared_converter(DocumentConverter, False, 300)
    warm_s = time.perf_counter() - t0
    print(f"build_converter    : {fmt(build_s)}")
    print(f"shared lookup      : {fmt(warm_s)}")


if __name__ == "__main__":
    main()
