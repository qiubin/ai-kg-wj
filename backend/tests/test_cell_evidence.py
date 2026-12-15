"""Regression tests for automatic cell provenance and lossless pipe-table rows."""
from copy import deepcopy

import fitz

from app.core.config import Settings
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService


def audit_table(tmp_path, source, matrix):
    pdf = tmp_path / "table.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        for r, row in enumerate(source):
            for c, value in enumerate(row):
                page.insert_text((45 + c * 125, 50 + r * 22), value)
        doc.save(pdf)
    block = {"type": "table", "id": "table", "page_no": 1, "table": deepcopy(matrix),
             "metadata": {"bbox": [30, 30, 440, 240]}}
    parsed = {"blocks": [block]}
    attach_source_evidence(parsed, pdf)
    annotate_parse_issues(parsed)
    return parsed, block, pdf


def test_same_unit_swap_is_repaired_from_its_source_row(tmp_path):
    source = [["Item", "Dose"], ["Alpha", "10 mg"], ["Beta", "20 mg"]]
    parsed, block, _ = audit_table(tmp_path, source, [source[0], ["Alpha", "20 mg"], ["Beta", "10 mg"]])
    assert not parsed["quality"]["extraction_blocked"]
    assert block["table"] == source
    assert block["metadata"]["original_table"][1][1] == "20 mg"
    assert {cell["page_no"] for cell in block["metadata"]["native_matrix"]["cells"]} == {1}


def test_swapped_numeric_columns_within_row_are_detected(tmp_path):
    source = [["Item", "Low", "High"], ["Alpha", "10", "30"], ["Beta", "20", "40"]]
    parsed, block, _ = audit_table(tmp_path, source, [source[0], ["Alpha", "30", "10"], source[2]])
    assert not parsed["quality"]["extraction_blocked"]
    assert block["table"] == source
    assert block["metadata"]["original_table"][1] == ["Alpha", "30", "10"]


def test_identifier_boundaries_are_significant(tmp_path):
    source = [["Item", "Identifiers"], ["Alpha", "123 456"], ["Beta", "23 4567"]]
    parsed, block, _ = audit_table(tmp_path, source, [source[0], ["Alpha", "12 3456"], source[2]])
    assert not parsed["quality"]["extraction_blocked"]
    assert block["table"] == source
    assert block["metadata"]["original_table"][1][1] == "12 3456"


def test_bracketed_blank_is_recovered_exactly_once(tmp_path):
    import hashlib
    source = [["Name", "Code"], ["Alpha", "123 456"], ["Beta", "234 567"], ["Gamma", "345 678"]]
    parsed, block, path = audit_table(tmp_path, source, [*source[:2], ["Beta", ""], source[3]])
    attach_source_evidence(parsed, path)
    annotate_parse_issues(parsed)
    assert block["table"] == source and not parsed["quality"]["extraction_blocked"]
    repair = next(cell for cell in block["metadata"]["native_matrix"]["cells"]
                  if cell["row"] == 2 and cell["column"] == 1)
    assert block["metadata"]["original_table"][2][1] == "" and repair["bbox"][0] > 100
    assert parsed["source_pdf"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert any("234 567" in b["text"] for b in parsed["source_pdf"]["pages"][0]["text_blocks"])
    chunks = ChunkService(Settings(parsed_dir=tmp_path)).build_chunks(parsed, "test")
    assert any("Beta\t234 567" in c.content and c.metadata.get("native_matrix") for c in chunks)


def test_ambiguous_repeated_label_keeps_original_evidence(tmp_path):
    source = [["Item", "ID"], ["Alpha", "123"], ["Alpha", "234"], ["Gamma", "345"]]
    parsed, block, _ = audit_table(tmp_path, source, [*source[:2], ["Alpha", ""], source[3]])
    assert block["table"][2][1] == "" and not block["metadata"].get("cell_repairs")
    assert parsed["quality"]["extraction_blocked"]


def test_ragged_markdown_survives_parse_gate_and_chunks(tmp_path):
    path = tmp_path / "record.md"
    path.write_text("Original source record.\n\n| Key | Value |\n| --- | --- |\n"
                    "| Alpha | A\\|B | overflow-12345 |\n\nEnd of the source record.", "utf8")
    settings = Settings(parsed_dir=tmp_path)
    parsed = ParseRouter(settings).parse(path)
    table, = [b for b in parsed["blocks"] if b["type"] == "table"]
    assert table["table"][1] == ["Alpha", "A|B", "overflow-12345"]
    assert parsed["quality"]["extraction_blocked"]
    assert table["metadata"]["review_reasons"] == ["ragged_table"]
    chunks = ChunkService(settings).build_chunks(parsed, "test")
    assert any("Alpha\tA|B\toverflow-12345" in c.content for c in chunks)

def test_overlapping_digit_boxes_follow_printed_order():
    from app.parsing.table_rec import extract_pdf_vector_tokens
    class Page:
        def get_text(self, kind, clip):
            spans = [{"text": char, "size": 8, "origin": [x, y],
                      "bbox": [x, y - 11, x + 8, y + 8]}
                     for y, value in [(20, "<120"), (40, ">=140"), (60, "100"), (80, "110")]
                     for i, char in enumerate(value) for x in [20 + i * 4]]
            return {"blocks": [{"type": 0, "lines": [{"spans": spans}]}]}
    tokens = extract_pdf_vector_tokens(Page(), fitz.Rect(0, 0, 100, 100), 100, 100, 72)
    assert [token[1] for token in tokens] == ["<120", ">=140", "100", "110"]


def test_grid_must_account_for_every_token_under_its_header():
    from app.parsing.cell_evidence import matches_native_grid
    rows = [["Item", "Code"], ["Alpha", "120"], ["Beta", "140"]]
    tokens = []
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            x, y = c * 70, r * 20
            tokens.append(([(x,y),(x+32,y),(x+32,y+8),(x,y+8)], text, 1))
    assert matches_native_grid(rows, tokens)
    assert not matches_native_grid([rows[0], ["Alpha", "140"], ["Beta", "120"]], tokens)
    assert not matches_native_grid(rows, tokens[:-1])


def test_filtered_extraction_reads_only_whole_source_matched_passages(tmp_path):
    import json
    from io import BytesIO
    from app.db.database import Database
    from app.services.document_service import DocumentService
    from app.services.knowledge_center_service import KnowledgeCenterService
    from app.parsing.diagnostics import require_extractable_document, set_chunk_extraction_scope
    from app.services.chunk_service import ChunkDraft

    safe = "A complete statement records the original value as 120 units."
    wrong = safe.replace("120", "102")
    ref = "The applicable exceptions and limits are listed in Table 1."
    parsed = {"source_pdf": {"sha256": "digest", "pages": [
                {"page_no": 1, "text_blocks": [{"text": safe + " " + ref}]},
                {"page_no": 2, "text_blocks": [{"text": "Unresolved values."}]}]},
              "blocks": [{"id": "body", "type": "text", "page_no": 1},
                         {"id": "t", "type": "table", "page_no": 2, "table": [["unresolved"]]}],
              "quality": {"source_page_count": 2, "coverage_ratio": 1.0}}
    annotate_parse_issues(parsed)
    drafts = [ChunkDraft(content=txt, page_no=pg, section_title=None, content_type="text",
                         metadata={"block_id":"body", "content_type":"text", **extra})
              for txt, pg, extra in [(safe,1,{}),(wrong,1,{}),(ref,1,{}),(safe,1,{"page_range":[1,2]})]]
    set_chunk_extraction_scope(parsed, drafts)
    q = parsed["quality"]
    assert [c.metadata["extraction_eligible"] for c in drafts] == [True, False, False, False]
    require_extractable_document({"status":"parsed", "parse_quality":q})
    settings = Settings(data_dir=tmp_path, parsed_dir=tmp_path/"parsed", upload_dir=tmp_path/"uploads",
                        sqlite_path=tmp_path/"sample.db")
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    docs = DocumentService(db, settings)
    doc_id = docs.create_document("extraction.txt","text/plain",BytesIO(safe.encode()))["id"]
    docs.store_chunks(doc_id, "extraction", drafts, q)
    with db.connect() as conn:
        conn.execute("UPDATE documents SET status='parsed',parse_quality_json=? WHERE id=?", (json.dumps(q), doc_id))
    kc = KnowledgeCenterService(db,settings)
    assert kc._document_text(doc_id)[0] == safe
    assert [row["content"] for row in kc._retrieval_chunks(doc_id, wrong)] == [safe]
    assert len(docs.get_chunks(doc_id)) == 4
    q["dropped_pages"] = [2]
    import pytest
    with pytest.raises(ValueError):
        require_extractable_document({"status":"parsed","parse_quality":q})
    with db.connect() as conn:
        conn.execute("UPDATE chunks SET metadata_json='{}' WHERE doc_id=?", (doc_id,))
    with pytest.raises(ValueError):
        kc._retrieval_chunks(doc_id, wrong)

def test_partial_rerun_preserves_full_knowledge_and_replaces_its_own_snapshot(tmp_path):
    import json
    from io import BytesIO
    from unittest.mock import patch
    from app.db.database import Database
    from app.services.document_service import DocumentService
    from app.services.knowledge_center_service import KnowledgeCenterService

    settings = Settings(data_dir=tmp_path, parsed_dir=tmp_path/"parsed", upload_dir=tmp_path/"uploads",
                        sqlite_path=tmp_path/"sample.db")
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    doc_id = DocumentService(db,settings).create_document("source.txt","text/plain",BytesIO(b"Original data"))["id"]
    kc = KnowledgeCenterService(db,settings)
    spec = {"catalog":[{"id":"summary","label":"Summary"}],"properties":[]}
    full = {"content":{"summary":"Full document data."}}
    partial = {"content":{"summary":"Source matched paragraph."}}
    scope = {"mode":"partial","eligible_chunks":1,"excluded_chunks":2}
    with patch.object(kc, "_knowledge_quality", return_value=(1.0, [])):
        full_id = kc._persist_knowledge(doc_id, "Source", "1", "template", spec, full)[0]
        with db.connect() as conn:
            conn.execute("UPDATE documents SET parse_quality_json=? WHERE id=?",
                         (json.dumps({"extraction_scope":scope}),doc_id))
        old = kc._persist_knowledge(doc_id, "Source", "1", "template", spec, partial)[0]
        current = kc._persist_knowledge(doc_id, "Source", "1", "template", spec, partial)[0]
    with db.connect() as conn:
        assert {r["id"] for r in conn.execute("SELECT id FROM knowledge_items")} == {full_id,current}
        assert conn.execute("SELECT count(*) FROM knowledge_sections WHERE knowledge_id=?", (old,)).fetchone()[0] == 0
        saved = conn.execute("SELECT content_json FROM knowledge_items WHERE id=?", (current,)).fetchone()[0]
        assert json.loads(saved)["extraction_scope"] == scope


def test_asymmetric_wide_left_column_still_detects_swapped_doses(tmp_path):
    pdf = tmp_path / "asymmetric.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        # Narrow left-aligned header "Drug" with wide data rows; narrow right column "Dose".
        page.insert_text((30, 50), "Drug")
        page.insert_text((230, 50), "Dose")
        page.insert_text((30, 72), "AtorvastatinCalciumTablet")
        page.insert_text((230, 72), "20 mg")
        page.insert_text((30, 94), "RosuvastatinCalciumTablet")
        page.insert_text((230, 94), "10 mg")
        doc.save(pdf)
    block = {
        "type": "table", "id": "t_asym", "page_no": 1,
        "table": [
            ["Drug", "Dose"],
            ["AtorvastatinCalciumTablet", "10 mg"],
            ["RosuvastatinCalciumTablet", "20 mg"],
        ],
        "metadata": {"bbox": [20, 30, 320, 120]},
    }
    parsed = {"blocks": [block]}
    attach_source_evidence(parsed, pdf)
    annotate_parse_issues(parsed)
    assert not parsed["quality"]["extraction_blocked"]
    assert [row[1] for row in block["table"][1:]] == ["20 mg", "10 mg"]
    assert block["metadata"]["original_table"][1][1] == "10 mg"


def test_matched_page_checks_subsequent_occurrences_on_same_page():
    from app.parsing.diagnostics import _matched_page

    sentence = "A complete clinical recommendation records the exact target threshold as 140 mmHg."
    # First occurrence sits inside a clipped clause; second occurrence is a clean standalone sentence.
    native = {1: f"Summary prefix {sentence} 但另有规定。{sentence}"}
    assert _matched_page(sentence, {1}, native) == 1


def test_subprocess_parse_pool_parses_pdfs_concurrently(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from app.parsing.worker import SubprocessParsePool

    settings = Settings(parsed_dir=tmp_path / "parsed", parser_text_layer_min_chars_per_page=10)
    paths = []
    for idx in range(2):
        p = tmp_path / f"pool_{idx}.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 100), f"Section {idx + 1} clinical guideline text " * 12)
        doc.save(str(p))
        doc.close()
        paths.append(p)

    pool = SubprocessParsePool(size=2, max_tasks=4)
    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            futs = [ex.submit(pool.parse, settings, p, None, 30) for p in paths]
            results = [f.result() for f in futs]
        assert "Section 1" in results[0]["text"]
        assert "Section 2" in results[1]["text"]
    finally:
        pool.shutdown()

def test_native_prose_restores_two_column_order_and_excludes_table_and_image():
    from app.parsing.native_prose import native_reading_blocks
    with fitz.open() as pdf:
        page = pdf.new_page()
        for row in range(6):
            page.insert_text((30,100+row*20), f"Left column paragraph line {row}.")
            page.insert_text((330,100+row*20), f"Right column paragraph line {row}.")
        page.insert_text((30,300),"Table row must stay in its table.")
        blocks = native_reading_blocks(page,[[20,280,280,310]])
    lines = [b["text"] for b in blocks]
    assert lines == [f"Left column paragraph line {r}." for r in range(6)] + [
                    f"Right column paragraph line {r}." for r in range(6)]
    assert len({b["id"] for b in blocks}) == 12


def test_native_prose_fix_keeps_body_on_same_page_as_bad_table(tmp_path):
    from app.parsing.diagnostics import annotate_parse_issues, set_chunk_extraction_scope
    from app.services.chunk_service import ChunkDraft
    body = "A complete original paragraph contains the correct value of 120 units."
    native = {"id":"native_1_0","type":"text","page_no":1,"text":body,"metadata":{"native_prose":True}}
    bad = {"id":"bad","type":"table","page_no":1,"table":[["unresolved"]],
           "metadata":{"bbox":[20,500,280,650]}}
    parsed={"blocks":[bad], "source_pdf":{"sha256":"digest","pages":[
             {"page_no":1,"text_blocks":[{"text":body}],"reading_blocks":[native]}]},
            "quality":{"source_page_count":1,"coverage_ratio":1.0}}
    annotate_parse_issues(parsed)
    chunks=[ChunkDraft(body,1,None,metadata={"block_id":"native_1_0","block_ids":["native_1_0"]})]
    set_chunk_extraction_scope(parsed,chunks)
    assert chunks[0].metadata["extraction_eligible"]
    assert parsed["quality"]["extraction_scope"]["affected_pages"] == [1]
    bad["metadata"]["suspected_diagram"]=True
    annotate_parse_issues(parsed)
    set_chunk_extraction_scope(parsed,chunks)
    assert not chunks[0].metadata["extraction_eligible"]


def test_native_prose_with_normal_table_or_figure_citation_stays_eligible():
    from app.parsing.diagnostics import annotate_parse_issues, set_chunk_extraction_scope
    from app.services.chunk_service import ChunkDraft

    body = (
        "4.5 诊断流程\n"
        "临床诊断应结合病史与超声检查（见图2）。"
        "成人临床诊断标准为左心室舒张末任意节段室壁厚度≥15 mm，具体分级见表1。"
    )
    native = {"id": "native_1_0", "type": "text", "page_no": 1, "text": body,
              "metadata": {"native_prose": True}}
    bad = {"id": "bad", "type": "table", "page_no": 2, "table": [["unresolved"]],
           "metadata": {"bbox": [20, 500, 280, 650]}}
    parsed = {
        "blocks": [bad],
        "source_pdf": {
            "sha256": "digest",
            "pages": [
                {"page_no": 1, "text_blocks": [{"text": body}], "reading_blocks": [native]},
                {"page_no": 2, "text_blocks": [{"text": "unresolved"}], "reading_blocks": []},
            ],
        },
        "quality": {"source_page_count": 2, "coverage_ratio": 1.0},
    }
    annotate_parse_issues(parsed)
    chunks = [ChunkDraft(body, 1, "2.适应证与禁忌证(见表)", metadata={"block_id": "native_1_0", "block_ids": ["native_1_0"]})]
    set_chunk_extraction_scope(parsed, chunks)
    assert len(chunks) == 1
    assert chunks[0].metadata["extraction_eligible"] is True
    assert chunks[0].metadata.get("exclusion_reason") is None


def test_chunk_service_filters_front_meta_stray_refs_and_orphan_headings():
    service = ChunkService(Settings(_env_file=None))
    blocks = [
        {"id": "b1", "type": "text", "page_no": 1, "text": "通信作者:张梅,山东大学齐鲁医院心内科,济南250012,Email:daixh@vip"},
        {"id": "b2", "type": "text", "page_no": 1, "text": "sinacom;张运,山东大学齐鲁医院心内科,济南250012,Email:zhangyun@sdu"},
        {"id": "b3", "type": "text", "page_no": 1, "text": "基金项目:国家重点研发计划(2021YFF0501403)"},
        {"id": "b4", "type": "text", "page_no": 1, "text": "(2021SFGC0503)"},
        {"id": "b5", "type": "text", "page_no": 1, "text": "DOI:10.3760cmajcn131148-20240429-00259"},
        {"id": "b6", "type": "text", "page_no": 1, "text": "CorrespondingauthorZhangMeiDepartmentofCardiology"},
        {"id": "b7", "type": "text", "page_no": 1, "text": "QiluHospitalofShandongUniversityJinan250012ChinaEmailzhangyun@sdueducn"},
        {"id": "b8", "type": "text", "page_no": 1, "text": "摘要"},
        {"id": "b9", "type": "text", "page_no": 1, "text": "肥厚型心肌病是常见的遗传性心肌病，超声心动图是首选诊断方法。"},
        {"id": "b10", "type": "heading", "page_no": 2, "level": 1, "text": "2.适应证与禁忌证(见表)"},
        {"id": "b11", "type": "heading", "page_no": 2, "level": 1, "text": "3.检查方法"},
        {"id": "b12", "type": "text", "page_no": 2, "text": "患者左侧卧位同步行超声心动图检查，测量左心室流出道压差。"},
        {"id": "b13", "type": "heading", "page_no": 5, "level": 1, "text": "参考文献"},
        {"id": "b14", "type": "text", "page_no": 5, "text": "1 MaronBJ Hypertrophic cardiomyopathy. Lancet 2013."},
        {"id": "b15", "type": "text", "page_no": 6, "text": "附件1 临床检查报告模板"},
        {"id": "b16", "type": "text", "page_no": 6, "text": "36 SheikhKH PearceFB KissloJ UseofDoppler"},
        {"id": "b17", "type": "text", "page_no": 6, "text": "JChest1990972389-395DOI10.1378chest97.2"},
        {"id": "b18", "type": "text", "page_no": 6, "text": "收稿日期2024-04-29"},
        {"id": "b19", "type": "text", "page_no": 6, "text": "超声心动图检查测量指标包括左心室流出道压力阶差与室壁厚度。"},
    ]
    chunks = service.build_chunks({"blocks": blocks}, "guide")
    joined = "\n".join(c.content for c in chunks)
    assert "通信作者" not in joined
    assert "QiluHospital" not in joined
    assert "2021SFGC0503" not in joined
    assert "SheikhKH" not in joined
    assert "收稿日期" not in joined
    assert not any(c.content.strip() == "2.适应证与禁忌证(见表)" for c in chunks)
    assert "超声心动图是首选诊断方法" in joined
    assert "患者左侧卧位同步行超声心动图检查" in joined
    assert "左心室流出道压力阶差与室壁厚度" in joined


def test_native_prose_places_wide_heading_after_upper_right_column():
    from app.parsing.native_prose import native_reading_blocks

    with fitz.open() as pdf:
        page = pdf.new_page(width=540, height=400)
        for row in range(5):
            page.insert_text((30, 50 + row * 16), f"Left upper line {row}.")
            page.insert_text((300, 50 + row * 16), f"Right upper line {row}.")
        page.insert_text((180, 160), "Full-width centered appendix title spanning columns")
        for row in range(3):
            page.insert_text((30, 210 + row * 16), f"Left lower line {row}.")
            page.insert_text((300, 210 + row * 16), f"Right lower line {row}.")
        blocks = native_reading_blocks(page, [])
    lines = [b["text"] for b in blocks]
    assert lines.index("Right upper line 4.") < lines.index("Full-width centered appendix title spanning columns")
    assert lines.index("Full-width centered appendix title spanning columns") < lines.index("Left lower line 0.")

def test_flat_boolean_table_is_recovered_without_filling_blank_marks(tmp_path):
    source=[["Capability","Center A","Center B"],["Diagnosis","X","X"],["Imaging","X",""]]
    # Use actual tick glyphs embedded in a CJK font, including a clipped note.
    path=tmp_path/"boolean.pdf"
    with fitz.open() as pdf:
        page=pdf.new_page()
        for ri,row in enumerate(source):
            for ci,value in enumerate(row):
                if value:
                    page.insert_text((40+ci*160,60+ri*22),value.replace("X","√"),fontname="china-s",fontsize=10)
        pdf.save(path)
    parsed={"blocks":[{"id":"b","type":"table","page_no":1,"text":"Table 1",
                      "table":[["Capability Center A Center B Diagnosis √ √ Imaging √"]],
                      "metadata":{"bbox":[30,40,550,115]}}]}
    attach_source_evidence(parsed,path)
    annotate_parse_issues(parsed)
    b=parsed["blocks"][0]
    assert len(b["table"])==3 and len(b["table"][0])==3
    assert b["table"][2][-1]==""
    assert b["metadata"]["native_matrix"]["method"]=="native_boolean_grid"
    assert b["metadata"]["native_grid_verified"]
    assert not parsed["quality"]["extraction_blocked"]


def test_wrapped_dose_cells_are_grouped_under_source_drug_rows(tmp_path):
    path=tmp_path/"doses.pdf"
    with fitz.open() as pdf:
        page=pdf.new_page()
        for x,text in [(40,"Drug"),(180,"Dose"),(400,"Effect")]:
            page.insert_text((x,50),text)
        for x,y,text in [(40,80,"Alpha"),(180,80,"5mg"),(400,80,"Slow"),
                         (180,100,"then10mg"),(400,100,"thenfast"),
                         (40,130,"Beta"),(180,130,"20mg"),(400,130,"Instant")]:
            page.insert_text((x,y),text)
        pdf.save(path)
    old=[["Drug","Dose","Effect"],["Alpha","wrong","Slow"],["","then10mg","thenfast"],
         ["Beta","20mg","Instant"]]
    parsed={"blocks":[{"id":"dose","type":"table","page_no":1,"text":"Table 1",
                      "table":old,"metadata":{"bbox":[30,30,520,150]}}]}
    attach_source_evidence(parsed,path)
    annotate_parse_issues(parsed)
    b=parsed["blocks"][0]
    assert b["table"]==[["Drug","Dose","Effect"],["Alpha","5mg\nthen10mg","Slow\nthenfast"],
                        ["Beta","20mg","Instant"]]
    assert b["metadata"]["original_table"]==old
    assert b["metadata"]["native_matrix"]["method"]=="native_wrapped_rows"
    assert not parsed["quality"]["extraction_blocked"]
