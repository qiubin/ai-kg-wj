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
