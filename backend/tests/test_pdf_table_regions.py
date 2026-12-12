"""PDF layout regressions: merged row labels, embedded line breaks and adjacent figures."""
from copy import deepcopy

import fitz
import pytest

from app.core.config import Settings
from app.parsing.cell_evidence import recover_native_matrix
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.services.chunk_service import ChunkService


def _audit(tmp_path, rows, entries, *, frame=False):
    path = tmp_path / "layout.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        for x, y, text in entries:
            page.insert_text((x, y), text, fontsize=10)
        if frame:
            page.draw_rect(fitz.Rect(30, 180, 500, 310))
        pdf.save(path)
    block = {"type": "table", "id": "b1", "page_no": 1, "text": "Table 1",
             "metadata": {"bbox": [20, 20, 350, 320]}, "table": deepcopy(rows)}
    parsed = {"blocks": [block], "quality": {"coverage_ratio": 1, "source_page_count": 1}}
    attach_source_evidence(parsed, path)
    annotate_parse_issues(parsed)
    return parsed, block, path


def test_merged_labels_must_match_adjacent_empty_slots_and_original_rows(tmp_path):
    entries = [(40, 45, "Code"), (180, 45, "Details"), (40, 65, "A"), (180, 65, "First"),
               (40, 85, "B"), (40, 105, "Ba"), (180, 105, "Second"), (180, 119, "line"),
               (40, 145, "C"), (180, 145, "Last")]
    rows = [["Code", "Details"], ["A", "First"], ["BBa", "Second"], ["", ""], ["C", "Last"]]
    parsed, block, _ = _audit(tmp_path, rows, entries)
    assert block["table"][2:4] == [["B", ""], ["Ba", "Second\nline"]]
    assert block["metadata"]["original_table"] == rows
    assert block["metadata"]["native_grid_verified"]
    chunks = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "test")
    assert "B\t\nBa\tSecond line\nC\tLast" in chunks[0].content
    assert not parsed["quality"]["extraction_blocked"]
    rows[2][0] = "BaB"
    _, ambiguous, _ = _audit(tmp_path, rows, entries)
    assert not ambiguous["metadata"].get("native_grid_verified")
    assert ambiguous["table"] == rows


def test_tsv_keeps_wrapped_cell_on_one_row_even_when_split(tmp_path):
    rows = [["Label", "Value"], *[[f"R{i}", "对照研\n究\t5 mg\n10 mg"] for i in range(50)]]
    service = ChunkService(Settings(_env_file=None, chunk_size=150, parser_max_table_chunk_chars=380))
    block = {"type": "table", "id": "b", "text": "Table 1", "page_no": 1, "table": rows}
    drafts = service.build_chunks({"blocks": [block]}, "sample")
    assert len(drafts) > 1
    body = [line for draft in drafts for line in draft.content.splitlines()[2:]]
    assert body == [f"R{i}\t对照研究 5 mg 10 mg" for i in range(50)]
    assert rows[1][1] == "对照研\n究\t5 mg\n10 mg"


@pytest.mark.parametrize("frame,extra,expected", [(True, False, True), (False, False, False), (True, True, False)])
def test_flowchart_requires_frame_and_preserves_both_branches(tmp_path, frame, extra, expected):
    entries = [(40, 45, "Gene"), (190, 45, "Rate"), (40, 70, "Alpha"), (190, 70, "<1"),
               (40, 95, "Beta"), (190, 95, "12"), (40, 125, "Note: units"),
               (50, 205, "Start"), (50, 240, "Left"), (390, 240, "Right"),
               (50, 290, "Figure 2 Algorithm")]
    if extra:
        entries.append((21, 200, "X"))
    rows = [["Gene", "Rate"], ["Alpha", ""], ["Beta", "12"], ["Note: units", ""],
            ["Left", ""], ["Figure 2 Algorithm", ""]]
    parsed, block, path = _audit(tmp_path, rows, entries, frame=frame)
    if not expected:
        assert len(parsed["blocks"]) == 1 and block["table"] == rows
        assert parsed["quality"]["extraction_blocked"]
        return
    for _ in range(2):
        assert len(parsed["blocks"]) == 2
        assert block["table"] == [["Gene", "Rate"], ["Alpha", "<1"], ["Beta", "12"]]
        assert block["metadata"]["original_table"] == rows
        assert block["metadata"]["table_footnote"] == "Note: units"
        assert block["metadata"]["bbox"][3] == 180
        assert [issue["code"] for issue in parsed["quality"]["issues"]] == ["suspected_diagram"]
        chunks = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "test")
        table, diagram = chunks
        assert table.metadata["extraction_eligible"] and "Figure" not in table.content
        assert "Alpha\t<1" in table.content and table.content.count("Note: units") == 1
        assert not diagram.metadata["extraction_eligible"]
        assert "Left" in diagram.content and "Right" in diagram.content
        assert parsed["quality"]["extraction_scope"]["mode"] == "partial"
        attach_source_evidence(parsed, path)
        annotate_parse_issues(parsed)


def test_stacked_unit_header_preserves_decimal_and_literal_dash():
    def token(x, y, value):
        return ([(x, y), (x+20, y), (x+20, y+8), (x, y+8)], value, 1)

    tokens = [token(110, 20, "Rate"), token(10, 25, "Code"), token(110, 30, "(%)"),
              token(10, 50, "A"), token(100, 50, "13."), token(117, 50, "6"),
              token(10, 70, "B"), token(110, 70, "-")]
    block = {"table": [["Code", "Rate(%)"], ["A", "13.6"], ["B", ""]]}
    result = recover_native_matrix(block, tokens, 1, (0, 0))
    assert result["method"] == "native_stacked_header"
    assert result["table"] == [["Code", "Rate(%)"], ["A", "13.6"], ["B", "-"]]
    assert "13.6" in result["source_text"]
    # Neither swapped values nor an unaccounted-for source token may pass.
    assert recover_native_matrix(block, tokens + [token(170, 70, "X")], 1, (0, 0)) is None
    block["table"][1][1] = "16.3"
    assert recover_native_matrix(block, tokens, 1, (0, 0)) is None


@pytest.mark.parametrize("misaligned", [False, True])
def test_striped_grid_needs_consistent_fills_and_keeps_every_row(tmp_path, misaligned):
    path = tmp_path / "striped.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=300)
        page.insert_text((40, 44), "Table 3", fontsize=9)
        for y in (50, 70, 190):
            page.draw_line((20, y), (380, y))
        for ri in (0, 2, 4):
            y = 70 + ri * 20
            xs = [20, 140, 248 if ri == 2 and misaligned else 260, 380]
            for left, right in zip(xs, xs[1:]):
                page.draw_rect((left, y, right, y+20), color=None, fill=(.9, .9, .9))
        rows = [["Item", "Dose", "Code"], *[[f"Drug {i}", f"{i}.5 mg", "123 456"] for i in range(6)]]
        for ri, row in enumerate(rows):
            for ci, value in enumerate(row):
                page.insert_text((35 + ci * 120, 64 + ri * 20), value, fontsize=10)
        pdf.save(path)
    parsed = {"blocks": [
        {"id": "a", "type": "table", "text": "Table 3", "page_no": 1, "table": [rows[0], rows[1]],
         "metadata": {"table_method": "local-model", "bbox": [20, 50, 380, 90]}},
        {"id": "b", "type": "text", "page_no": 1, "text": "Drug 1", "metadata": {"bbox": [20, 90, 380, 170]}},
        {"id": "c", "type": "table", "page_no": 1, "table": [rows[-1]],
         "metadata": {"table_method": "ruled", "bbox": [20, 170, 380, 190], "table_footnote": "Note: sample"}},
    ]}
    for _ in range(2):
        attach_source_evidence(parsed, path)
        annotate_parse_issues(parsed)
        if misaligned:
            assert len(parsed["blocks"]) == 3
            assert not parsed["blocks"][0]["metadata"].get("native_grid_verified")
            return
        block, = parsed["blocks"]
        assert block["table"] == rows
        assert block["metadata"]["native_grid_verified"]
        assert block["metadata"]["table_footnote"] == "Note: sample"
        assert len(block["metadata"]["original_blocks"]) == 3
        assert len(block["metadata"]["native_matrix"]["cells"]) == len(rows) * 3
        assert not parsed["quality"]["extraction_blocked"]


def _inventory_pdf(path, columns=4, scale=1, *, split=False, ambiguous=False, missing=False):
    """A non-medical narrow table sharing the page with an unrelated column."""
    width = columns * 74
    rows = [["Part", "Price\n(USD)", *[f"Bin {i}" for i in range(2, columns)]],
            *[[f"SKU-{r}", f"{r}.25", *[f"{r}/{c}" for c in range(2, columns)]] for r in range(10)]]
    with fitz.open() as pdf:
        page = pdf.new_page(width=(width * 2 + 64) * scale, height=320 * scale)

        def write(x, y, value, size=8):
            page.insert_text((x * scale, y * scale), value, fontsize=size * scale)

        write(25, 40, "Inventory" if missing else "Table 42 Inventory")
        write(width + 55, 63, "This text must stay outside the table.")
        for y in (46, 72, 252):
            page.draw_line((20 * scale, y * scale), ((20 + width) * scale, y * scale))
            page.draw_line(((40 + width) * scale, (y+1) * scale), ((40 + 2*width) * scale, (y+1) * scale))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                x = 20 + 74 * c
                if r % 2:
                    y = 72 + (r - 1) * 18
                    cuts = [x, x+37, x+74] if split and r == 9 and c == 1 else [x, x+74]
                    for start, end in zip(cuts, cuts[1:]):
                        page.draw_rect(tuple(v * scale for v in (start, y, end, y+18)),
                                       color=None, fill=(.9, .9, .9))
                for line, part in enumerate(text.splitlines()):
                    write(x+5, 56+11*line if not r else 66+18*r, part)
                if ambiguous and (r, c) == (2, 1):
                    write(x+24, 97, "2", size=5)
        pdf.save(path)
    return rows


@pytest.mark.parametrize("columns,scale", [(3, .7), (4, 1.), (6, 1.4), (9, 1.8)])
def test_native_route_handles_narrow_inventory_and_wrapped_headers(tmp_path, monkeypatch, columns, scale):
    from app.parsing import router

    path = tmp_path / "inventory.pdf"
    expected = _inventory_pdf(path, columns, scale)
    runner = router.ParseRouter(Settings(_env_file=None, parsed_dir=tmp_path))
    monkeypatch.setattr(router, "extract_lineless_tables", lambda *a, **kw: pytest.fail("duplicate model run"))
    with fitz.open(path) as pdf:
        entry, = runner._page_tables(path, 1, pdf[0], object())
    assert entry["method"] == "native_striped_grid"
    assert entry["matrix"] == expected
    assert entry["block"].text == "Table 42 Inventory"
    assert entry["rect"][2] < (20 + columns * 74 + 5) * scale


@pytest.mark.parametrize("problem", ["split", "missing", "ambiguous"])
def test_native_route_never_verifies_uncertain_inventory(tmp_path, problem):
    from app.parsing.striped_tables import detect_striped_tables

    path = tmp_path / "inventory.pdf"
    _inventory_pdf(path, **{problem: True})
    with fitz.open(path) as pdf:
        found = detect_striped_tables(pdf[0])
    if problem != "ambiguous":
        assert not found
        return
    entry, = found
    block = dict(type="table", id="b", page_no=1, table=entry["matrix"], text=entry["title"],
                 metadata=dict(table_method=entry["method"], bbox=list(entry["rect"])))
    parsed = dict(blocks=[block], quality=dict(coverage_ratio=1, source_page_count=1))
    attach_source_evidence(parsed, path)
    assert [i["code"] for i in annotate_parse_issues(parsed)] == ["ambiguous_cell_layout"]
    grid = block["metadata"]["native_matrix"]
    assert grid["uncertain_cells"] == [[2, 1]]
    assert any(c.get("glyphs") for c in grid["cells"])
    assert not block["metadata"].get("native_grid_verified")
    assert parsed["quality"]["extraction_blocked"]
    chunks = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "sample")
    assert all(not c.metadata.get("extraction_eligible") for c in chunks if c.content_type == "table")


@pytest.mark.parametrize("defect", [None, "two_labels", "disjoint_heading", "shifted_fill"])
def test_hierarchical_heading_and_variable_row_heights(tmp_path, defect):
    from app.parsing.striped_tables import detect_striped_tables

    path = tmp_path / "sales.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=415, height=350)
        page.insert_text((40, 41), "Table 8 Sales", fontsize=10)
        for y in (50, 80, 292):
            page.draw_line((20, y), (380, y))
        page.draw_line((140, 65), (380, 65))
        page.insert_text((36, 70), "Team", fontsize=9)
        page.insert_text((235, 61), "Orders", fontsize=9)
        if defect == "disjoint_heading":
            page.insert_text((320, 61), "Other", fontsize=9)
        for x, label in [(160, "Open"), (290, "Closed")]:
            page.insert_text((x, 76), label, fontsize=9)
        cuts = [80, 111, 150, 191, 244, 292]
        for index, (y, end) in enumerate(zip(cuts, cuts[1:])):
            if index % 2:
                xs = [20, 140, 267 if index == 3 and defect == "shifted_fill" else 260, 380]
                for x, right in zip(xs, xs[1:]):
                    page.draw_rect((x, y, right, end), color=None, fill=(.8, .8, .8))
            page.insert_text((30, y+12), f"Team {index}", fontsize=9)
            page.insert_text((160, y+12), f"S{index}.1", fontsize=9)
            page.insert_text((160, y+24), f"S{index}.2", fontsize=9)
            if index == 3:
                page.insert_text((280, y+12), "X", fontsize=9)
            if index == 2 and defect == "two_labels":
                page.insert_text((30, y+24), "extra", fontsize=9)
        pdf.save(path)
    with fitz.open(path) as pdf:
        detected = detect_striped_tables(pdf[0])
    if defect:
        assert detected == []
        return
    entry, = detected
    assert entry["matrix"][0] == ["Team", "Orders / Open", "Orders / Closed"]
    assert entry["matrix"][4] == ["Team 3", "S3.1\nS3.2", "X"]
    assert len(entry["matrix"]) == 6
    block = dict(type="table", id="b", page_no=1, table=entry["matrix"], text=entry["title"],
                 metadata=dict(table_method=entry["method"], bbox=list(entry["rect"])))
    parsed = dict(blocks=[block], quality=dict(coverage_ratio=1, source_page_count=1))
    attach_source_evidence(parsed, path)
    assert not annotate_parse_issues(parsed)
    assert block["metadata"]["native_matrix"]["column_group"]["columns"] == [1, 2]
    assert block["metadata"]["native_grid_verified"]
    chunk, = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "sample")
    assert "Team 3\tS3.1 S3.2\tX" in chunk.content
    assert len(chunk.content.splitlines()) == 7
