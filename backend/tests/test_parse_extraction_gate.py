"""Source-conservation and extraction eligibility regressions (no LLM calls)."""
import asyncio
from io import BytesIO
from unittest.mock import AsyncMock

import fitz
import pytest

from app.parsing.diagnostics import (
    annotate_parse_issues, attach_source_evidence, extraction_blockers,
    require_extractable_document,
)
from app.core.config import Settings
from app.db.database import Database
from app.services.document_service import DocumentService


@pytest.mark.parametrize("quality", [
    {"coverage_ratio": .8, "effective_coverage_ratio": 1., "dropped_pages": [9, 10]},
    {"failed_pages": [3]},
    {"coverage_ratio": .97},
    {"flat_table_count": 1},
])
def test_partial_or_flat_legacy_artifacts_cannot_extract(quality):
    with pytest.raises(ValueError, match="暂不可用于抽取"):
        require_extractable_document({"id": "doc", "status": "parsed", "parse_quality": quality})


@pytest.mark.parametrize("code", [
    "missing_table_numbers", "missing_table_text", "missing_table_measurements",
    "flat_table", "ragged_table", "suspected_diagram", "image_table",
])
def test_high_readability_never_overrides_source_issues(code):
    assert extraction_blockers({"score": 1., "issues": [{"code": code, "message": "source mismatch", "page_no": 2}]}) == ["第 2 页：source mismatch"]


def test_sparse_merged_cells_remain_a_warning_and_reannotation_clears_gate():
    parsed = {"blocks": [{"id": "t", "type": "table", "table": [["A", ""], ["B", ""]]}]}
    annotate_parse_issues(parsed)
    assert parsed["quality"]["needs_review"]
    assert not parsed["quality"]["extraction_blocked"]
    parsed["blocks"][0]["table"] = [["A\nB"]]
    annotate_parse_issues(parsed)
    assert parsed["quality"]["extraction_blocked"]
    parsed["blocks"][0]["table"] = [["Drug", "Dose"], ["A", "5mg"]]
    annotate_parse_issues(parsed)
    assert not parsed["quality"]["extraction_blocked"]
    assert not parsed["quality"]["blocking_reasons"]


@pytest.mark.parametrize("matrix,bad", [
    ([["A", "5 mg"], ["B", "10 ml"]], False),
    ([["A", "10 mg"], ["B", "5 ml"]], True),
])
def test_number_unit_reassignment_is_detected_even_with_identical_characters(tmp_path, matrix, bad):
    path = tmp_path / "measurements.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 100), "A 5 mg")
    page.insert_text((50, 125), "B 10 ml")
    pdf.save(path)
    pdf.close()
    parsed = {"blocks": [{"id": "t", "type": "table", "page_no": 1,
                           "table": matrix, "metadata": {"bbox": [40, 75, 250, 140]}}]}
    attach_source_evidence(parsed, path)
    annotate_parse_issues(parsed)
    assert parsed["quality"]["extraction_blocked"] is bad
    if bad:
        assert "missing_table_measurements" in parsed["blocks"][0]["metadata"]["review_reasons"]
        assert parsed["blocks"][0]["metadata"]["source_regions"]


def test_table_caption_number_does_not_look_like_lost_cell(tmp_path):
    path = tmp_path / "caption.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 100), "Table 1")
    page.insert_text((50, 125), "A 5mg")
    pdf.save(path)
    pdf.close()
    parsed = {"blocks": [{"id": "t", "type": "table", "text": "Table 1", "page_no": 1,
                           "table": [["A", "5mg"]], "metadata": {"bbox": [40, 75, 250, 140]}}]}
    attach_source_evidence(parsed, path)
    assert not parsed["blocks"][0]["metadata"].get("source_numbers_missing")


def test_empty_chunk_output_is_failed_instead_of_success(tmp_path):
    settings = Settings(data_dir=tmp_path, upload_dir=tmp_path / "uploads",
                        parsed_dir=tmp_path / "parsed", sqlite_path=tmp_path / "test.db")
    settings.ensure_dirs()
    service = DocumentService(Database(settings.sqlite_path), settings)
    service.structure.confirm_headings = AsyncMock(return_value=None)
    doc = service.create_document("one-letter.txt", "text/plain", BytesIO(b"A"))
    with pytest.raises(ValueError, match="没有可用切片"):
        asyncio.run(service.parse_document(doc["id"]))
    assert service.get_document(doc["id"])["status"] == "failed"


def test_legacy_quality_is_upgraded_on_read(tmp_path):
    # No file parsing or writes are needed to derive the new gate.
    service = object.__new__(DocumentService)
    doc = {}
    service._attach_quality_fields(doc, {"flat_table_count": 1, "score": 1.})
    assert doc["parse_quality"]["extraction_blocked"]
    assert doc["parse_quality"]["score_kind"] == "readability_not_accuracy"


def test_clean_pdf_upload_parse_chunks_search_and_gate(tmp_path):
    settings = Settings(data_dir=tmp_path, upload_dir=tmp_path / "uploads",
                        parsed_dir=tmp_path / "parsed", sqlite_path=tmp_path / "test.db",
                        parser_subprocess_enabled=False)
    settings.ensure_dirs()
    pdf = fitz.open()
    for index in range(2):
        page = pdf.new_page()
        page.insert_text((50, 70), f"Section {index + 1}")
        for line in range(8):
            page.insert_text((50, 100 + line * 20), "Hypertension requires clinical assessment and blood pressure monitoring.")
    raw = pdf.tobytes()
    pdf.close()
    service = DocumentService(Database(settings.sqlite_path), settings)
    service.structure.confirm_headings = AsyncMock(return_value=None)
    doc = service.create_document("clean.pdf", "application/pdf", BytesIO(raw))
    result = asyncio.run(service.parse_document(doc["id"]))
    current = service.get_document(doc["id"])
    assert result["chunk_count"] > 0
    assert current["status"] == "parsed"
    assert current["parse_quality"]["coverage_ratio"] == 1.
    assert not current["parse_quality"]["extraction_blocked"]
    require_extractable_document(current)
    assert {c["page_no"] for c in service.get_chunks(doc["id"])} == {1, 2}
    found, total = service.search_chunks("Hypertension", doc_id=doc["id"])
    assert total > 0 and found


@pytest.mark.parametrize("ok,blocked,strict,exit_code", [
    (False, False, False, 1),
    (True, True, True, 1),
    (True, True, False, 0),
    (True, False, True, 0),
])
def test_json_evaluation_exit_code_reflects_requested_acceptance(tmp_path, monkeypatch, capsys, ok, blocked, strict, exit_code):
    from scripts import eval_parser
    sample = tmp_path / "sample.pdf"
    sample.touch()
    argv = ["eval_parser.py", str(sample), "--json"]
    if strict:
        argv.append("--require-extractable")
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(eval_parser, "evaluate_file", lambda *args: {"ok": ok, "extraction_blocked": blocked})
    assert eval_parser.main() == exit_code
    assert '"ok"' in capsys.readouterr().out


def test_cross_page_merged_table_deduped_header_passes_conservation(tmp_path):
    from app.parsing.base import ParseBlock
    from app.parsing.postprocess import merge_cross_page_tables

    pdf_path = tmp_path / "xpage.pdf"
    pdf = fitz.open()
    for page_rows in (
        [["Drug", "Dose"], ["Alpha", "10 mg"]],
        [["Drug", "Dose"], ["Beta", "20 mg"]],
    ):
        page = pdf.new_page()
        for r, row in enumerate(page_rows):
            for c, val in enumerate(row):
                page.insert_text((50 + c * 120, 100 + r * 22), val)
    pdf.save(pdf_path)
    pdf.close()

    b1 = ParseBlock(type="table", text="Table 1", page_no=1,
                    table=[["Drug", "Dose"], ["Alpha", "10 mg"]],
                    metadata={"bbox": [40, 80, 300, 145]})
    b2 = ParseBlock(type="table", text="Table 1 (continued)", page_no=2,
                    table=[["Drug", "Dose"], ["Beta", "20 mg"]],
                    metadata={"bbox": [40, 80, 300, 145]})
    merged, count = merge_cross_page_tables([b1, b2])
    assert count == 1 and len(merged) == 1
    parsed = {"blocks": [merged[0].to_dict()]}
    attach_source_evidence(parsed, pdf_path)
    annotate_parse_issues(parsed)
    assert not parsed["quality"]["extraction_blocked"]
    assert not parsed["blocks"][0]["metadata"].get("source_characters_missing")
    assert not parsed["blocks"][0]["metadata"].get("source_numbers_missing")

    # Dropping a real value from page 2 must still block even with deduped_headers.
    parsed["blocks"][0]["table"][2][1] = ""
    attach_source_evidence(parsed, pdf_path)
    annotate_parse_issues(parsed)
    assert parsed["quality"]["extraction_blocked"]
    assert "20" in parsed["blocks"][0]["metadata"].get("source_numbers_missing", [])


def test_roman_class_equivalents_and_footnote_do_not_false_block(tmp_path):
    pdf_path = tmp_path / "roman_footnote.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 100), "Item Grade Dose")
    page.insert_text((50, 122), "A")
    page.insert_text((90, 122), "I类", fontname="china-s")
    page.insert_text((140, 122), "5 µg")
    page.insert_text((50, 144), "B")
    page.insert_text((90, 144), "II类", fontname="china-s")
    page.insert_text((140, 144), "10 µg")
    page.insert_text((50, 166), "注: 见说明1", fontname="china-s")
    pdf.save(pdf_path)
    pdf.close()

    parsed = {
        "blocks": [{
            "id": "t1",
            "type": "table",
            "text": "表1 推荐",
            "page_no": 1,
            "table": [["Item", "Grade", "Dose"], ["A", "Ⅰ类", "5 μg"], ["B", "Ⅱ类", "10 μg"]],
            "metadata": {
                "bbox": [40, 80, 300, 180],
                "table_footnote": "注: 见说明1",
            },
        }]
    }
    attach_source_evidence(parsed, pdf_path)
    annotate_parse_issues(parsed)
    assert not parsed["quality"]["extraction_blocked"]
    assert not parsed["blocks"][0]["metadata"].get("source_characters_missing")
    assert not parsed["blocks"][0]["metadata"].get("source_numbers_missing")


def test_extraction_chunks_view_blocks_legacy_and_malformed_documents(tmp_path):
    import json
    import sqlite3

    db_path = tmp_path / "legacy.db"
    # Simulate a pre-upgrade DB before parse_quality_json existed.
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.executescript(
        """
        CREATE TABLE documents (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            title TEXT NOT NULL,
            mime_type TEXT,
            status TEXT NOT NULL,
            file_path TEXT NOT NULL,
            parsed_path TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE chunks (
            id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL,
            doc_title TEXT NOT NULL,
            content TEXT NOT NULL,
            page_no INTEGER,
            section_title TEXT,
            chunk_index INTEGER NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    now = "2026-01-01T00:00:00Z"
    raw_conn.execute(
        "INSERT INTO documents VALUES ('doc_legacy_flat','a.pdf','A','application/pdf','parsed','a.pdf',NULL,NULL,?,?)",
        (now, now),
    )
    raw_conn.execute(
        "INSERT INTO chunks VALUES ('c1','doc_legacy_flat','A','bad content',1,'',0,?,?)",
        (json.dumps({"parse_quality": {"flat_table_count": 1, "score": 1.0}}), now),
    )
    raw_conn.execute(
        "INSERT INTO documents VALUES ('doc_clean','b.pdf','B','application/pdf','parsed','b.pdf',NULL,NULL,?,?)",
        (now, now),
    )
    raw_conn.execute(
        "INSERT INTO chunks VALUES ('c2','doc_clean','B','clean content',1,'',0,?,?)",
        (json.dumps({"parse_quality": {"coverage_ratio": 1.0, "score": 1.0}}), now),
    )
    raw_conn.commit()
    raw_conn.close()

    # Initialize Database -> adds column, backfills legacy gates, creates view.
    db = Database(db_path)
    with db.connect() as conn:
        # Also insert a row with malformed parse_quality_json and a row missing extraction_blocked.
        conn.execute(
            "INSERT INTO documents(id,filename,title,mime_type,status,file_path,parse_quality_json,created_at,updated_at) "
            "VALUES ('doc_corrupt','c.pdf','C','application/pdf','parsed','c.pdf','{broken',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO chunks VALUES ('c3','doc_corrupt','C','corrupt content',1,'',0,'{}',?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO documents(id,filename,title,mime_type,status,file_path,parse_quality_json,created_at,updated_at) "
            "VALUES ('doc_unmigrated_drop','d.pdf','D','application/pdf','parsed','d.pdf',?,?,?)",
            (json.dumps({"dropped_pages": [2], "score": 0.9}), now, now),
        )
        conn.execute(
            "INSERT INTO chunks VALUES ('c4','doc_unmigrated_drop','D','dropped content',1,'',0,'{}',?)",
            (now,),
        )
        visible = [r["doc_id"] for r in conn.execute("SELECT doc_id FROM extraction_chunks").fetchall()]
    assert visible == ["doc_clean"]


def test_cloud_parser_pdf_runs_source_evidence_and_extraction_gate(tmp_path):
    from unittest.mock import patch
    from app.clients.parser_client import ParserClient

    pdf_path = tmp_path / "cloud_tbl.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((50, 100), "Hypertension guideline medication dosage table " * 6)
    page.insert_text((50, 140), "Drug Dose")
    page.insert_text((50, 162), "Alpha 150 mg")
    pdf.save(pdf_path)
    pdf.close()

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "text": "Hypertension guideline medication dosage table " * 6,
                "pages": [{"page_no": 1, "text": "Hypertension guideline medication dosage table " * 6}],
                "blocks": [
                    {"id": "b1", "type": "text", "page_no": 1, "text": "Hypertension guideline medication dosage table " * 6},
                    {"id": "b2", "type": "table", "page_no": 1, "text": "Table 1",
                     "table": [["Drug", "Dose"], ["Alpha", ""]],
                     "metadata": {"bbox": [40, 125, 260, 175]}},
                ],
            }

    class FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return FakeResp()

    settings = Settings(parsed_dir=tmp_path / "parsed", parser_api_url="http://fake-cloud/parse")
    client = ParserClient(settings)
    with patch("app.clients.parser_client.httpx.AsyncClient", return_value=FakeAsyncClient()):
        parsed = asyncio.run(client.parse(pdf_path))
    assert parsed["quality"]["extraction_blocked"] is True
    assert "150" in parsed["blocks"][1]["metadata"].get("source_numbers_missing", [])
