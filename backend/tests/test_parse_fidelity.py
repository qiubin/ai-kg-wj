"""Regression tests for source conservation, column relationships and cancellation."""
import asyncio
import json
import threading
import time
from unittest.mock import Mock, patch

import fitz
from docx import Document
from docx.oxml import parse_xml

from app.clients.parser_client import ParserClient
from app.core.config import Settings
from app.parsing.base import ParseBlock
from app.parsing.docx_engine import DocxEngine
from app.parsing.postprocess import merge_cross_page_tables, merge_cross_page_paragraphs
from app.parsing.table_rec import extract_lineless_tables, extract_pdf_vector_tokens, _fragmented_numeric_cells
from app.parsing.worker import SubprocessParseRunner
from app.parsing.diagnostics import attach_source_evidence, annotate_parse_issues
from app.services.chunk_service import ChunkService, heading_key
from app.services.table_recovery_service import TableRecoveryService


def settings(tmp_path, **kw):
    return Settings(parsed_dir=tmp_path, **kw)


def test_different_unlabelled_tables_never_merge():
    a = ParseBlock(type="table", page_no=1, table=[["Drug", "Dose"], ["A", "5mg"]], metadata={"bbox": [40, 500, 500, 750]})
    b = ParseBlock(type="table", page_no=2, table=[["Test", "Range"], ["K", "3.5-5.5"]], metadata={"bbox": [40, 60, 500, 300]})
    out, count = merge_cross_page_tables([a, b])
    assert count == 0 and len(out) == 2


def test_repeated_data_row_not_mistaken_for_second_header():
    rows = [["Drug", "Dose"], ["A", "5mg"]]
    a = ParseBlock(type="table", text="Table 1", page_no=1, table=rows)
    b = ParseBlock(type="table", text="Table 1 continued", page_no=2, table=rows)
    out, count = merge_cross_page_tables([a, b])
    assert count == 1
    assert out[0].table == [rows[0], rows[1], rows[1]]


def test_similar_rows_with_one_different_cell_are_never_deleted():
    a = ParseBlock(type="table", text="Table 1", page_no=1,
                   table=[["A", "5mg", "oral", "daily", "adult"]])
    b = ParseBlock(type="table", text="Table 1 continued", page_no=2,
                   table=[["B", "5mg", "oral", "daily", "adult"]])
    out, count = merge_cross_page_tables([a, b])
    assert count == 1 and len(out[0].table) == 2


def test_section_and_numbered_heading_are_stitch_boundaries():
    a = ParseBlock(type="text", text="This paragraph has no sentence ending and continues", page_no=1, metadata={"bbox": [40, 700, 500, 750]})
    b = ParseBlock(type="text", text="1.2 Another numbered section starts here", page_no=2, metadata={"bbox": [40, 60, 500, 100]})
    assert merge_cross_page_paragraphs([a, b])[1] == 0


def test_docx_textbox_once_with_break_and_unknown_page(tmp_path):
    path = tmp_path / "textbox.docx"
    doc = Document()
    p = doc.add_paragraph()
    p._element.append(parse_xml('<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:drawing><w:txbxContent><w:p><w:r><w:t>Dose 300mg</w:t><w:br/><w:t>Once daily</w:t></w:r></w:p></w:txbxContent></w:drawing></w:r>'))
    doc.save(path)
    parsed = DocxEngine(path).parse().to_dict()
    assert parsed["text"].count("Dose 300mg") == 1
    assert "300mg\nOnce" in parsed["text"]
    chunks = ChunkService(settings(tmp_path)).build_chunks(parsed, "Word")
    assert chunks and all(c.page_no is None for c in chunks)


def test_mixed_image_region_uses_ocr_and_vector_failure_falls_back(tmp_path):
    path = tmp_path / "mixed.pdf"
    doc = fitz.open()
    p = doc.new_page()
    for x, y, text in [(60, 100, "Drug name"), (260, 100, "Dose range"), (60, 130, "Medicine A"), (260, 130, "5mg once")]:
        p.insert_text((x, y), text)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 30), 0)
    pix.clear_with(255)
    p.insert_image(fitz.Rect(60, 145, 400, 170), pixmap=pix)
    doc.save(path)
    doc.close()
    rec = Mock()
    rec.recognize.return_value = [["Drug", "Dose"], ["Medicine A", "5mg"]]
    assert extract_lineless_tables(path, 1, rec, (40, 70, 450, 190))
    assert rec.recognize.call_args.kwargs == {}  # no vector-only tokens
    rec.reset_mock()
    rec.recognize.side_effect = [None, [["Drug", "Dose"], ["Medicine A", "5mg"]]]
    with patch("app.parsing.table_rec._clip_has_raster_image", return_value=False):
        assert extract_lineless_tables(path, 1, rec, (40, 70, 450, 190))
    assert rec.recognize.call_count == 2


def test_queued_worker_expires_without_starting(tmp_path):
    runner = SubprocessParseRunner()
    runner._lock.acquire()
    runner._ensure_worker = Mock()
    def release():
        time.sleep(0.08)
        runner._lock.release()
    thread = threading.Thread(target=release)
    thread.start()
    try:
        try:
            runner.parse(settings(tmp_path), tmp_path / "x.pdf", timeout_seconds=0.02)
            assert False, "expired queue must fail"
        except TimeoutError:
            pass
        assert not runner._ensure_worker.called
    finally:
        thread.join()


def test_cancelled_client_never_submits_queued_pdf(tmp_path):
    async def run():
        client = ParserClient(settings(tmp_path))
        client.heavy_gate = threading.BoundedSemaphore(1)
        client.heavy_gate.acquire()
        runner = Mock()
        with patch.object(client.router.cache, "cache_key", return_value="x"), patch.object(client.router.cache, "get", return_value=None), patch("app.clients.parser_client.get_subprocess_parse_runner", return_value=runner):
            task = asyncio.create_task(client._parse_local(tmp_path / "x.pdf", None))
            await asyncio.sleep(0.03)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            client.heavy_gate.release()
            await asyncio.sleep(0.15)
            assert not runner.parse.called
    asyncio.run(run())


def test_model_cannot_drop_duplicate_or_invent_source_fragments():
    fragments = ["Drug", "Dose", "A", "5mg"]
    validate = TableRecoveryService.validate_candidate
    assert validate({"uncertain": False, "rows": [[[0], [1]], [[2], [3]]]}, fragments) == [["Drug", "Dose"], ["A", "5mg"]]
    for rows in [[[[0], [1]], [[2], [99]]], [[[0], [1]], [[2], [2]]], [[[0], [1]], [[2], []]], [[[0], [1]], [[2], ["10mg"]]]]:
        assert validate({"uncertain": False, "rows": rows}, fragments) is None


def test_explicit_tabs_recover_and_model_candidate_never_overwrites(tmp_path):
    async def run():
        llm = Mock()
        llm.light_model.return_value = "deepseek-flash"
        async def chat(*a, **kw):
            return json.dumps({"uncertain": False, "rows": [[[0], [1]], [[2], [3]]]})
        llm._chat = chat
        service = TableRecoveryService(settings(tmp_path), llm)
        explicit = {"blocks": [{"id": "b1", "type": "table", "table": [["Drug\tDose\nA\t5mg"]]}]}
        await service.recover(explicit)
        assert explicit["blocks"][0]["table"] == [["Drug", "Dose"], ["A", "5mg"]]
        original = [["Drug\nDose\nA\n5mg"]]
        flat = {"blocks": [{"id": "b1", "type": "table", "table": original}]}
        await service.recover(flat)
        assert flat["blocks"][0]["table"] == original
        meta = flat["blocks"][0]["metadata"]
        assert meta["needs_review"] and meta["table_recovery_candidate"] == [["Drug", "Dose"], ["A", "5mg"]]
    asyncio.run(run())


def test_tiny_tables_and_row_group_doses_survive_chunking(tmp_path):
    chunker = ChunkService(settings(tmp_path, chunk_size=100, parser_max_table_chunk_chars=400))
    tiny = {"id": "tiny", "type": "table", "table": [["A", "B"], ["1", "2"]]}
    assert chunker.build_chunks({"blocks": [tiny]}, "doc")[0].content.endswith("A\tB\n1\t2")
    rows = [["Drug", "Dose"]]
    for i in range(8):
        rows += [[f"Drug{i}", "A" * 120], ["", f"5.{i}mg " + "B" * 120]]
    chunks = chunker.build_chunks({"blocks": [{"id": "table", "type": "table", "table": rows}]}, "doc")
    recovered = []
    for c in chunks:
        start, end = c.metadata["source_row_range"]
        recovered.extend(rows[start:end])
        for i in range(8):
            if f"Drug{i}\t" in c.content:
                assert f"5.{i}mg" in c.content
    assert recovered == rows[1:]


def test_fused_heading_does_not_delete_first_body_character(tmp_path):
    chunker = ChunkService(settings(tmp_path))
    blocks = [{"id": "b1", "type": "text", "text": "1.3.5 过量饮酒 长期过量饮酒会增加患病风险。", "page_no": 1},
              {"id": "b2", "type": "heading", "text": "4.4.11 Friedreich 共济失调", "page_no": 1}]
    content = "\n".join(c.content for c in chunker.build_chunks({"blocks": blocks}, "doc"))
    assert "长期过量饮酒" in content
    assert "Friedreich 共济失调" in content


def test_banner_fused_with_body_is_not_discarded(tmp_path):
    text = "·650·中华超声影像学杂志2024年8月第33卷第8期 Chin起压力感受性反射，交感神经兴奋，使心率反应性加快。"
    chunker = ChunkService(settings(tmp_path))
    chunks = chunker.build_chunks({"blocks": [{"type": "text", "text": text, "page_no": 6}]}, "doc")
    assert "起压力感受性反射" in "".join(c.content for c in chunks)


def test_missing_table_numbers_are_visible_and_original_evidence_survives(tmp_path):
    path = tmp_path / "numbers.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "TTN 188840 613765")
    doc.save(path)
    doc.close()
    parsed = {"blocks": [{"id": "b1", "type": "table", "text": "Table 1", "page_no": 1,
                         "table": [["Gene", "OMIM"], ["TTN", ""]],
                         "metadata": {"bbox": [40, 70, 300, 120]}}]}
    attach_source_evidence(parsed, path)
    annotate_parse_issues(parsed)
    assert parsed["quality"]["needs_review"]
    chunks = ChunkService(settings(tmp_path)).build_chunks(parsed, "doc")
    assert "188840 613765" in chunks[0].content
    assert chunks[0].metadata["needs_review"]


def test_measurements_are_not_cut_at_hard_boundary_or_overlap():
    text = "甲" * 17 + "140mmHg" + "乙" * 19 + "5.25mg" + "丙" * 20
    chunks = ChunkService._sliding_window(text, size=20, overlap=4)
    for value in ("140mmHg", "5.25mg"):
        assert any(value in c for c in chunks)
    assert all(not c.startswith(("40mmHg", "0mmHg", ".25mg", "25mg")) for c in chunks)


def test_tall_font_boxes_and_y_offsets_do_not_reorder_digits():
    spans = []
    for i, char in enumerate("1995"):
        spans.append({"text": char, "bbox": [10 + i * 5, 49 - i * .2, 15 + i * 5, 75], "size": 10, "origin": [10 + i * 5, 63]})
    spans += [{"text": "Dose", "bbox": [80, 54, 110, 65], "size": 10},
              {"text": "Medicine", "bbox": [10, 84, 60, 95], "size": 10},
              {"text": "5mg", "bbox": [80, 84, 100, 95], "size": 10}]
    page = Mock()
    page.get_text.return_value = {"blocks": [{"type": 0, "lines": [{"spans": spans}]}]}
    tokens = extract_pdf_vector_tokens(page, fitz.Rect(0, 0, 120, 120), 120, 120, dpi=72)
    assert [t[1] for t in tokens] == ["1995", "Dose", "Medicine", "5mg"]
    assert float(tokens[0][0][2][1] - tokens[0][0][0][1]) < 15


def test_standalone_heading_is_attached_to_its_table(tmp_path):
    parsed = {"blocks": [{"id": "h", "type": "heading", "text": "4 诊断", "level": 1, "page_no": 1},
                         {"id": "t", "type": "table", "page_no": 2, "table": [["项目", "阈值"], ["血压", "140mmHg"]]}]}
    chunks = ChunkService(settings(tmp_path)).build_chunks(parsed, "doc")
    assert len(chunks) == 1 and chunks[0].content_type == "table"
    assert "4 诊断" in chunks[0].content and "血压\t140mmHg" in chunks[0].content
    assert chunks[0].metadata["page_range"] == [1, 2]


def test_reviewed_heading_prefix_offset_uses_source_whitespace(tmp_path):
    chunks = ChunkService(settings(tmp_path)).build_chunks(
        {"blocks": [{"id": "b", "type": "text", "text": "1.2诊断患者应接受规范检查。", "page_no": 1}]},
        "doc", {heading_key("1.2 诊断"): "1.2 诊断"},
    )
    assert "患者应接受规范检查" in "".join(c.content for c in chunks)


def test_broken_numeric_runs_trigger_ocr_without_rejecting_thousands():
    assert _fragmented_numeric_cells([["Year", "Sample"], ["1991", "90 55 36"], ["2002", "22 27 03"]])
    assert not _fragmented_numeric_cells([["Year", "Sample"], ["1991", "950 356"], ["2002", "272 023"]])
