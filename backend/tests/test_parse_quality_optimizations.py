"""Regression tests for document parsing quality optimizations."""
from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import fitz
import pytest
from fastapi import HTTPException

from app.api import documents as docs_api
from app.core.config import Settings
from app.db.database import Database
from app.parsing.base import BLOCK_HEADING, BLOCK_TABLE, BLOCK_TEXT, ParseBlock, ParseResult
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.parsing.docling_engine import DoclingEngine
from app.parsing.docx_engine import DocxEngine
from app.parsing.native_prose import _split_gutter_rows
from app.parsing.pdf_safety import _has_suspicious_measurement
from app.parsing.quality import assess_quality, is_garbled, is_low_quality
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService
from app.services.document_service import DocumentService


def _settings(tmp_path: Path) -> Settings:
    s = Settings(
        data_dir=tmp_path,
        upload_dir=tmp_path / "uploads",
        parsed_dir=tmp_path / "parsed",
        sqlite_path=tmp_path / "sqlite" / "test.db",
        parser_subprocess_enabled=False,
    )
    s.ensure_dirs()
    return s


def test_docling_single_batch_computes_failed_and_empty_pages(tmp_path):
    pdf_path = tmp_path / "three.pdf"
    doc = fitz.open()
    for idx in range(3):
        p = doc.new_page()
        p.insert_text((50, 100), f"Page {idx + 1} content for testing.")
    doc.save(pdf_path)
    doc.close()

    # Fake docling document where page 3 was dropped completely and page 2 had no blocks.
    fake_doc = SimpleNamespace(pages={1: object(), 2: object()})
    fake_blocks = [
        ParseBlock(type=BLOCK_TEXT, text="Page 1 body text.", page_no=1, order=1),
    ]

    class FakeConverter:
        def convert(self, path_str):
            return SimpleNamespace(document=fake_doc)

    engine = DoclingEngine(pdf_path, ocr=False, batch_pages=24)
    with mock.patch("app.parsing.docling_engine._shared_converter", return_value=FakeConverter()), \
         mock.patch.object(DoclingEngine, "_blocks_from_document", return_value=(fake_blocks, "")):
        result = engine.parse()

    assert result.metadata["source_page_count"] == 3
    assert result.metadata["processed_page_count"] == 2
    assert result.metadata["failed_pages"] == [3]
    assert result.metadata["empty_pages"] == [2, 3]


def test_router_force_reparse_bypasses_cache_and_honors_parse_mode(tmp_path):
    settings = _settings(tmp_path)
    txt_path = tmp_path / "sample.txt"
    txt_path.write_text("高血压防治指南正文内容。" * 30, encoding="utf-8")

    router = ParseRouter(settings)
    calls = 0
    orig_route = router._route

    def counting_route(file_path, mime_type, *, parse_mode="auto"):
        nonlocal calls
        calls += 1
        return orig_route(file_path, mime_type, parse_mode=parse_mode)

    with mock.patch.object(router, "_route", side_effect=counting_route):
        router.parse(txt_path)
        assert calls == 1
        router.parse(txt_path)  # cache hit
        assert calls == 1
        router.parse(txt_path, force_reparse=True)  # cache bypassed
        assert calls == 2

    # Verify PDF mode routing directly selects DoclingEngine with desired OCR flag.
    pdf_path = tmp_path / "guide.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 100), "Hypertension guideline text layer " * 15)
    pdf.save(pdf_path)
    pdf.close()

    eng_docling = router._route(pdf_path, "application/pdf", parse_mode="docling")
    assert isinstance(eng_docling, DoclingEngine) and eng_docling.ocr is False

    eng_ocr = router._route(pdf_path, "application/pdf", parse_mode="force_ocr")
    assert isinstance(eng_ocr, DoclingEngine) and eng_ocr.ocr is True

    with pytest.raises(ValueError, match="不支持的解析模式"):
        router.parse(pdf_path, parse_mode="invalid_mode")


def test_parse_api_rejects_invalid_mode(tmp_path):
    settings = _settings(tmp_path)
    service = DocumentService(Database(settings.sqlite_path), settings)
    doc = service.create_document("a.txt", "text/plain", BytesIO(("正文" * 80).encode("utf-8")))
    with pytest.raises(HTTPException) as ctx:
        asyncio.run(docs_api.parse_document(doc["id"], mode="bogus", service=service))
    assert ctx.value.status_code == 400


def test_quality_catches_pua_garbled_and_continuous_degradation():
    # PUA missing-CMap chars (U+E000..U+EFFF) must count as garbled, while Wingdings bullets do not.
    pua_blocks = [
        ParseBlock(type=BLOCK_TEXT, text="正常正文" + "\ue001\ue002\ue003\ue004" * 20, page_no=1, order=1),
    ]
    q_pua = assess_quality(pua_blocks, source_page_count=1, processed_page_count=1)
    assert q_pua["pua_char_count"] == 80
    assert is_garbled(q_pua)
    assert is_low_quality(q_pua)

    bullet_blocks = [
        ParseBlock(type=BLOCK_TEXT, text="\uf0b7 血压控制目标 <140/90 mmHg。\n" * 10, page_no=1, order=1),
    ]
    q_bullet = assess_quality(bullet_blocks, source_page_count=1, processed_page_count=1)
    assert q_bullet["pua_char_count"] == 0
    assert q_bullet["garbled_ratio"] == 0.0
    assert not is_low_quality(q_bullet)

    # Severely empty + flat tables + duplicate blocks should drop below 0.3 threshold.
    bad_blocks = [
        ParseBlock(type=BLOCK_HEADING, text="第一章", page_no=1, order=1),
        ParseBlock(type=BLOCK_HEADING, text="第二章", page_no=1, order=2),
        ParseBlock(type=BLOCK_TEXT, text="重复段落内容用于检验质量分是否真正反映空页和重复退化问题。" * 2, page_no=1, order=3),
        ParseBlock(type=BLOCK_TEXT, text="重复段落内容用于检验质量分是否真正反映空页和重复退化问题。" * 2, page_no=2, order=4),
        ParseBlock(type=BLOCK_TABLE, text="表1", page_no=1, order=5, table=[["压平表格内容"]]),
    ]
    q_bad = assess_quality(bad_blocks, source_page_count=10, processed_page_count=10, failed_pages=[])
    assert q_bad["empty_page_ratio"] == 0.8
    assert q_bad["score"] < 0.3
    assert is_low_quality(q_bad)


@pytest.mark.parametrize("text,expected", [
    ("The result was 166%", True),
    ("血压 30 mmH)", True),
    ("患者发病率为 125%", True),
    ("患者发病率约 166%", True),
    ("总有效率达 125%", True),
    ("患病率高达 135%", True),
    ("死亡率超过 115%", True),
    ("Prevalence above 150%", True),
    ("FEV1 占预计值的 110%", False),
    ("心血管事件风险增加 150%", False),
    ("心血管事件风险增加约 150%", False),
    ("ALT 超过正常上限 200%", False),
    ("ALT 超过正常上限约 200%", False),
    ("运动试验达到目标心率的 105%", False),
    ("Risk increased by 150% compared with baseline", False),
    ("ALT > 200% ULN requires discontinuation", False),
    # Mixed: one legit + one suspicious must still trigger!
    ("风险增加 150%，而另一组占比为 166%", True),
])
def test_suspicious_measurement_exempts_legit_clinical_over_100_percent(text, expected):
    assert _has_suspicious_measurement(text) is expected


def test_extraction_scope_reports_eligible_char_ratio(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    for y in range(60, 215, 20):
        page.insert_text((55, y), "Normal clinical prose about hypertension diagnosis and care.")
    page.insert_text((55, 235), "The result was 166%")
    pdf = tmp_path / "scope_chars.pdf"
    doc.save(pdf)
    doc.close()

    parsed = {"quality": {"coverage_ratio": 1, "source_page_count": 1}, "blocks": []}
    attach_source_evidence(parsed, pdf)
    annotate_parse_issues(parsed)
    ChunkService(Settings()).build_chunks(parsed, "test")

    scope = parsed["quality"].get("extraction_scope") or {}
    assert "eligible_chars" in scope and "total_chars" in scope
    assert 0.0 <= scope["eligible_char_ratio"] <= 1.0


def test_docx_counts_embedded_images_without_empty_blocks_and_warns(tmp_path):
    import docx
    from docx.oxml import parse_xml

    path = tmp_path / "with_img.docx"
    document = docx.Document()
    document.add_heading("第一章 概述", level=1)
    document.add_paragraph("这是一段完整的临床诊疗规范正文内容，用于测试 Word 内嵌图片检测。")
    img_p = document.add_paragraph()
    # Inject a minimal w:drawing node simulating an embedded image-only paragraph.
    drawing = parse_xml(
        '<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'
    )
    img_p.add_run()._r.append(drawing)
    document.save(path)

    result = DocxEngine(path).parse()
    assert result.metadata["embedded_image_count"] == 1
    assert all(b.text.strip() for b in result.blocks if b.type != BLOCK_TABLE)

    data = result.to_dict()
    issues = annotate_parse_issues(data)
    codes = [i["code"] for i in issues]
    assert "docx_embedded_images" in codes
    # Non-blocking warning: extraction remains allowed for text content.
    assert data["quality"]["extraction_blocked"] is False
    assert data["quality"]["needs_review"] is True
    assert data["quality"]["page_numbers_known"] is False


def test_split_gutter_rows_recovers_first_line_column_merge():
    # Simulated two-column page (mid = 300): line 1 merged left+right columns with a 18pt gutter,
    # followed by 6 paired lines below.
    rows = [
        {
            "x0": 40.0, "y0": 100.0, "x1": 560.0, "y1": 112.0,
            "parts": [(40.0, "肥厚型心肌病（HCM，"), (310.0, "（AHA）发表了第1部指南")],
            "part_ends": [290.0, 560.0],
        },
        # Single nearby paired row immediately below (y0=116) plus more further down to set page margins
        {"x0": 40.0, "y0": 116.0, "x1": 290.0, "y1": 128.0, "parts": [(40.0, "左栏第二行")], "part_ends": [290.0]},
        {"x0": 310.0, "y0": 116.0, "x1": 560.0, "y1": 128.0, "parts": [(310.0, "右栏第二行")], "part_ends": [560.0]},
    ]
    for i in range(5):
        y = 220.0 + i * 16.0
        rows.append({"x0": 40.0, "y0": y, "x1": 290.0, "y1": y + 12.0, "parts": [(40.0, f"左{i}")], "part_ends": [290.0]})
        rows.append({"x0": 310.0, "y0": y, "x1": 560.0, "y1": y + 12.0, "parts": [(310.0, f"右{i}")], "part_ends": [560.0]})

    out = list(_split_gutter_rows(rows, 300.0))
    first_two = ["".join(t for _, t in r["parts"]) for r in out[:2]]
    assert first_two == ["肥厚型心肌病（HCM，", "（AHA）发表了第1部指南"]


def test_empty_blank_page_ocr_retry_does_not_promote_to_failed_page(tmp_path):
    pdf_path = tmp_path / "blank_divider.pdf"
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((50, 100), "Chapter 1 hypertension guideline content " * 10)
    doc.new_page()  # genuine blank divider page 2
    p3 = doc.new_page()
    p3.insert_text((50, 100), "Chapter 2 scanned page content " * 10)
    doc.save(pdf_path)
    doc.close()

    base = ParseResult(
        title="blank_divider",
        blocks=[
            ParseBlock(type=BLOCK_TEXT, text="第一章 高血压防治指南正文。" * 20, page_no=1, order=1),
        ],
        file_name="blank_divider.pdf",
        parser_name="docling",
        metadata={
            "source_page_count": 3,
            "processed_page_count": 2,
            "failed_pages": [3],
            "empty_pages": [2, 3],
        },
    )

    class PartialOcrEngine(DoclingEngine):
        def parse(self):
            # Subset contains original pages [2, 3] -> temp pages [1, 2].
            # Page 2 (temp 1) is genuinely blank (0 blocks, not failed);
            # Page 3 (temp 2) is recovered by OCR.
            return ParseResult(
                title="retry",
                blocks=[
                    ParseBlock(type=BLOCK_TEXT, text="第二章 OCR 恢复的药物治疗推荐意见。" * 15, page_no=2, order=1),
                ],
                file_name="retry.pdf",
                parser_name="docling-ocr",
                metadata={
                    "source_page_count": 2,
                    "processed_page_count": 2,
                    "failed_pages": [],
                    "empty_pages": [1],
                },
            )

    router = ParseRouter(_settings(tmp_path))
    with mock.patch("app.parsing.router.DoclingEngine", PartialOcrEngine):
        outcome = router._retry_pages_with_docling(
            pdf_path, "application/pdf", base, [2, 3], ocr=True, replace=True
        )
    assert outcome is not None
    merged, quality = outcome
    assert quality["failed_pages"] == []
    assert quality["coverage_ratio"] == 1.0
    assert merged.metadata.get("empty_pages") == [2]
    assert merged.metadata.get("ocr_recovered_pages") == [3]

    data = merged.to_dict()
    data["quality"] = quality
    annotate_parse_issues(data)
    assert data["quality"]["extraction_blocked"] is False


def test_docx_nested_table_emits_non_blocking_review_warning(tmp_path):
    import docx
    from docx.oxml import parse_xml

    path = tmp_path / "nested.docx"
    document = docx.Document()
    document.add_paragraph("正文内容足够长以保证正常解析。")
    outer = document.add_table(rows=2, cols=2)
    outer.cell(0, 0).text = "项目"
    outer.cell(0, 1).text = "指标"
    outer.cell(1, 0).text = "血压"
    outer.cell(1, 1).text = "<140/90 mmHg"
    nested_tbl = parse_xml(
        '<w:tbl xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:tr><w:tc><w:p><w:r><w:t>内层</w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
    )
    outer.cell(1, 1)._tc.append(nested_tbl)
    document.save(path)

    result = DocxEngine(path).parse()
    assert result.metadata["nested_table_count"] == 1
    data = result.to_dict()
    issues = annotate_parse_issues(data)
    codes = [i["code"] for i in issues]
    assert "docx_nested_tables" in codes
    assert data["quality"]["nested_table_count"] == 1
    assert data["quality"]["extraction_blocked"] is False
    assert data["quality"]["needs_review"] is True
    assert data["quality"]["review_block_count"] == 0


def test_pdf_safety_review_block_count_ignores_none_block_ids(tmp_path):
    from app.parsing.pdf_safety import check_pdf_chunks
    from app.services.chunk_service import ChunkDraft

    parsed = {
        "source_pdf": {"pages": [{"page_no": 1, "review_regions": [], "numeric_marks": []}]},
        "quality": {
            "issues": [{"code": "docx_embedded_images", "message": "img", "block_id": None}],
        },
    }
    chunks = [
        ChunkDraft(content="患者发病率约 166%", page_no=1, section_title="s1", metadata={}),
    ]
    check_pdf_chunks(parsed, chunks)
    assert parsed["quality"]["review_block_count"] == 0
    assert chunks[0].metadata["extraction_eligible"] is False
