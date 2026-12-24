"""Regression checks for resolving a local ambiguity without widening extraction."""
from copy import deepcopy

import fitz
import pytest

from app.core.config import Settings
from app.parsing.diagnostics import annotate_parse_issues
from app.parsing.image_tables import _agree
from app.parsing.striped_tables import _compose
from app.parsing.table_regions import add_diagram_evidence
from app.parsing.vector_graph import trace_edges
from app.services.chunk_service import ChunkService


def test_composition_requires_a_reduced_radical_in_one_slot():
    glyphs = [(10, 20, "春", 10), (20, 20, "化", 8),
              (22, 15, "艹", 5), (30, 20, "季", 10)]
    result, components, value = _compose(list(reversed(glyphs)))
    assert (components, value) == ("艹化", "花")
    assert "".join(c[2] for c in result) == "春花季"
    for replacement in [(22, 20, "艹", 5), (22, 15, "艹", 10), (22, 15, "未", 5), (28, 15, "艹", 5)]:
        assert _compose([*glyphs[:2], replacement, glyphs[-1]]) is None


def _raster():
    table = [["Name", "Photo"], ["12 34 类", "[图像]"]]
    cells = [dict(row=r, column=c, rowspan=1, kind="image" if r and c else "ocr",
                  text=text, score=.995, min_score=.985, bbox=[0, 0, 40, 40])
             for r, row in enumerate(table) for c, text in enumerate(row)]
    return dict(cells=cells, scale=2, table=table)


@pytest.mark.parametrize("change", [
    {"text": "1234类"}, {"text": "12 34类+"}, {"min_score": .70}, {"score": .81},
    {"rowspan": 2}, {"column": 1}, {"bbox": [0, 0, 43, 40]},
])
def test_two_pass_ocr_rejects_disagreement(change):
    first = _raster()
    other = deepcopy(first)
    assert not _agree(first, other)
    other["scale"] = 2.6
    other["cells"][2]["text"] = "12 34类"
    assert _agree(first, other)
    other["cells"][2].update(change)
    assert not _agree(first, other)


def test_branch_with_horizontal_bus_and_two_labels():
    with fitz.open() as pdf:
        page = pdf.new_page()
        for x, y, label in [(100, 40, "Start"), (40, 160, "Accept"), (160, 160, "Reject")]:
            page.draw_rect((x, y, x+60, y+30))
            page.insert_text((x+5, y+18), label, fontsize=9)
        page.draw_line((130,70), (130,100))
        page.draw_line((70,100), (190,100))
        for x, label in [(70,"Y"), (190,"N")]:
            page.draw_line((x,100), (x,156))
            page.draw_polyline([(x,159), (x-2,153), (x+2,153), (x,159)], color=None, fill=(0,0,0))
            page.insert_text((x+2,130), label, fontsize=9)
        page.insert_text((40, 222), "Figure 1 Algorithm", fontsize=9)
        meta = dict(bbox=[20,25,240,230], suspected_diagram=True, isolated_diagram=True, needs_review=True)
        block = dict(id="fig", type="text", text="unordered text", page_no=1, metadata=meta)
        parsed = dict(blocks=[block], quality=dict(coverage_ratio=1, source_page_count=1),
                      source_pdf=dict(sha256="test", pages=[dict(page_no=1)]))
        add_diagram_evidence(parsed, pdf)
        assert annotate_parse_issues(parsed) == []
        edges = meta["diagram_evidence"]["edges"]
        assert [(e["source"], e["target"], e["label"]) for e in edges] == [(0,1,"Y"), (0,2,"N")]
        chunks = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "test")
        assert len(chunks) == 1 and chunks[0].metadata["extraction_eligible"]
        assert "N1 [N] → N3" in chunks[0].content
        assert "unordered text" not in chunks[0].content
        meta["diagram_evidence"]["relationships_verified"] = False
        assert annotate_parse_issues(parsed)[0]["code"] == "suspected_diagram"
        assert not ChunkService(Settings(_env_file=None)).build_chunks(parsed, "test")[0].metadata["extraction_eligible"]


def test_trace_rejects_unattached_duplicate_and_degenerate_paths():
    nodes = [{"bbox": [0,0,30,20]}, {"bbox": [0,60,30,80]}]
    line = ((15,20), (15,56))
    head = ((15,60), (15,54))
    assert trace_edges(nodes, [line], [head])
    for extra in [line, ((5,50), (25,50)), ((10,25), (10,25)), ((15,40), (33,40))]:
        assert not trace_edges(nodes, [line, extra], [head])
    assert not trace_edges(nodes, [line], [((18,60), (18,54))])
    assert not trace_edges(nodes + [{"bbox":[10,30,20,40]}], [line], [head])


def test_diagonal_line_and_angled_tip():
    nodes = [{"bbox":[0,0,20,20]}, {"bbox":[61,40,81,63]}]
    path = trace_edges(nodes, [((20,10),(57,47))], [((60,50),(56,46))])
    assert [(e["source"], e["target"]) for e in path] == [(0,1)]


def test_glyph_conservation_keeps_original_parts_without_excusing_other_loss(tmp_path):
    from app.parsing.diagnostics import attach_source_evidence
    from app.parsing.striped_tables import detect_striped_tables

    path = tmp_path / "stacked.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 40), "Table 3 Garden", fontsize=9)
        for y in (46, 70, 190):
            page.draw_line((20,y), (320,y))
        for i, title in enumerate(("Item", "ID", "Cost")):
            x = 20+i*100
            page.insert_text((x+6, 60), title, fontsize=9)
            for y in (70, 110, 150):
                page.draw_rect((x,y,x+100,y+20), color=None, fill=(.9,.9,.9))
            for j in range(6):
                if i or j:
                    page.insert_text((x+6, 84+20*j), str(i*10+j), fontsize=9)
        for x,y,size,ch in [(26,84,10,"春"), (36,84,8,"化"), (38,79,5,"艹"), (46,84,10,"季")]:
            page.insert_text((x,y), ch, fontsize=size, fontname="china-s")
        pdf.save(path)
    with fitz.open(path) as pdf:
        entry, = detect_striped_tables(pdf[0])
    assert entry["matrix"][1][0] == "春花季"
    block = dict(type="table", page_no=1, id="b", text=entry["title"], table=entry["matrix"],
                 metadata=dict(bbox=list(entry["rect"]), table_method=entry["method"]))
    parsed = {"blocks":[block], "quality":{"coverage_ratio":1,"source_page_count":1}}
    attach_source_evidence(parsed, path)
    assert not annotate_parse_issues(parsed)
    assert block["metadata"]["native_grid_verified"]
    block["table"][1][0] = "春季"
    attach_source_evidence(parsed, path)
    assert "missing_table_text" in [i["code"] for i in annotate_parse_issues(parsed)]


def test_ruled_grid_verifies_multiline_captionless_tables_and_repairs_displaced_subscript(tmp_path):
    from app.parsing.cell_evidence import recover_ruled_matrix
    from app.parsing.diagnostics import attach_source_evidence

    path = tmp_path / "ruled_rec.pdf"
    xs = [30, 230, 280, 330]
    ys = [40, 62, 108, 154]
    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=220)
        for ri in range(len(ys) - 1):
            for ci in range(len(xs) - 1):
                page.draw_rect((xs[ci], ys[ri], xs[ci + 1], ys[ri + 1]))
        page.insert_text((36, 55), "Recommendation", fontsize=9)
        page.insert_text((236, 55), "Class", fontsize=9)
        page.insert_text((286, 55), "Level", fontsize=9)
        page.insert_text((36, 78), "Assess patients with", fontsize=9)
        page.insert_text((36, 94), "echocardiography first", fontsize=9)
        page.insert_text((246, 86), "I", fontsize=9)
        page.insert_text((296, 86), "B", fontsize=9)
        # Inline subscript '2' in VCO2 on the same visual line
        page.insert_text((36, 124), "Check VE/VCO", fontsize=9)
        page.insert_text((93.5, 125.2), "2", fontsize=5.5)
        page.insert_text((97, 124), "slope > 35", fontsize=9)
        page.insert_text((36, 140), "for risk triage", fontsize=9)
        page.insert_text((246, 132), "IIa", fontsize=9)
        page.insert_text((296, 132), "C", fontsize=9)
        pdf.save(path)

    # Simulate pdfplumber displacing subscript '2' onto the following line.
    corrupted_rows = [
        ["Recommendation", "Class", "Level"],
        ["Assess patients with echocardiography first", "I", "B"],
        ["Check VE/VCOslope > 35 for risk 2 triage", "IIa", "C"],
    ]
    bbox = [xs[0], ys[0], xs[-1], ys[-1]]
    heading = {"id": "h1", "type": "heading", "page_no": 1, "text": "Clinical Guidance",
               "section_title": "Clinical Guidance", "metadata": {"bbox": [30, 15, 200, 32]}}
    table = {"id": "t1", "type": "table", "page_no": 1, "text": "表格", "section_title": "Clinical Guidance",
             "table": deepcopy(corrupted_rows),
             "metadata": {"bbox": bbox, "table_method": "ruled", "table_caption": ""}}
    # Also simulate an unrelated resolved block so partial extraction scope activates.
    resolved_fig = {"id": "f1", "type": "text", "page_no": 1, "text": "N1",
                    "metadata": {"bbox": [30, 170, 100, 190], "isolated_diagram": True,
                                 "diagram_evidence": {"caption": "Fig 1", "nodes": [{"text": "A"}, {"text": "B"}],
                                                      "edges": [{"source": 0, "target": 1}],
                                                      "relationships_verified": True}}}
    parsed = {"blocks": [heading, table, resolved_fig], "quality": {"coverage_ratio": 1, "source_page_count": 1}}
    attach_source_evidence(parsed, path)
    assert annotate_parse_issues(parsed) == []
    assert table["metadata"]["native_grid_verified"]
    assert table["metadata"]["native_matrix"]["method"] == "native_ruled_grid"
    assert "VE/VCO2slope > 35" in table["table"][2][0]
    assert table["metadata"]["original_table"] == corrupted_rows
    chunks = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "guide")
    table_chunk = next(c for c in chunks if c.content_type == "table")
    assert table_chunk.content.startswith("[TABLE] Clinical Guidance\n")
    assert table_chunk.metadata["extraction_eligible"]
    assert set(table_chunk.metadata["block_ids"]) == {"t1", "h1"}

    # Captionless verified table without any preceding heading must also be eligible.
    parsed_bare = {"blocks": [deepcopy(table), deepcopy(resolved_fig)],
                   "quality": {"coverage_ratio": 1, "source_page_count": 1},
                   "source_pdf": parsed["source_pdf"]}
    chunks_bare = ChunkService(Settings(_env_file=None)).build_chunks(parsed_bare, "guide")
    bare_chunk = next(c for c in chunks_bare if c.content_type == "table")
    assert bare_chunk.content.startswith("[TABLE]\n")
    assert bare_chunk.metadata["extraction_eligible"]

    # Negative check: swapped/wrong number in a cell must be rejected (fail closed).
    bad = deepcopy(table)
    bad["table"][2][0] = "Check VE/VCO2slope > 53 for risk triage"
    with fitz.open(path) as pdf:
        assert recover_ruled_matrix(bad, pdf[0], fitz.Rect(bbox)) is None


def test_striped_table_supports_two_line_caption_and_ignores_above_prose(tmp_path):
    from app.parsing.striped_tables import detect_striped_tables

    path = tmp_path / "twoline_caption.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=420, height=300)
        page.insert_text((30, 18), "Unrelated body paragraph ending above the table.", fontsize=9)
        page.insert_text((30, 34), "Table 5 Clinical Dosing Summary", fontsize=9)
        page.insert_text((30, 46), "for Adult Patients", fontsize=9)
        for y in (54, 76, 196):
            page.draw_line((20, y), (380, y))
        for i, title in enumerate(("Drug", "Dose", "Route")):
            x = 20 + i * 120
            page.insert_text((x + 6, 68), title, fontsize=9)
            for y in (76, 116, 156):
                page.draw_rect((x, y, x + 120, y + 20), color=None, fill=(.9, .9, .9))
            for j in range(6):
                page.insert_text((x + 6, 90 + 20 * j), f"V{i}{j}", fontsize=9)
        pdf.save(path)
    with fitz.open(path) as pdf:
        entry, = detect_striped_tables(pdf[0])
    assert entry["title"] == "Table 5 Clinical Dosing Summary for Adult Patients"
    assert "Unrelated" not in entry["title"]
    assert entry["rect"][1] > 20


def test_centered_multiline_branch_label_passes_while_misaligned_rejects():
    from app.parsing.vector_graph import bind_labels

    def run(x1, x2):
        with fitz.open() as pdf:
            page = pdf.new_page()
            nodes = [{"bbox": [100, 30, 180, 60], "text": "Start"},
                     {"bbox": [100, 150, 180, 180], "text": "End"}]
            edges = [{"source": 0, "target": 1, "path": [[140, 60], [140, 150]]}]
            # Line 1 width ~22pt, Line 2 width ~10pt, placed near the edge at x=140
            page.insert_text((x1, 100), "High", fontsize=9)
            page.insert_text((x2, 110), "ok", fontsize=9)
            return bind_labels(page, fitz.Rect(20, 20, 260, 200), nodes, edges), edges[0].get("label")

    ok, label = run(132, 137)  # center-aligned near x=142
    assert ok and label == "Highok"
    bad_ok, _ = run(132, 144)  # neither left-aligned nor center-aligned
    assert not bad_ok


def test_image_table_ocr_engine_is_cached(monkeypatch):
    from app.parsing import image_tables

    created = []

    class DummyOCR:
        def __init__(self):
            created.append(self)

    monkeypatch.setattr(image_tables, "_OCR_INSTANCE", None)
    monkeypatch.setitem(__import__("sys").modules, "rapidocr", __import__("types").SimpleNamespace(RapidOCR=DummyOCR))
    first = image_tables._get_ocr()
    second = image_tables._get_ocr()
    assert first is second and len(created) == 1
