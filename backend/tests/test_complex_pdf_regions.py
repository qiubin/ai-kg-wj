"""Non-clinical layouts with ambiguous cells, spans, scanned graphics and diagrams."""
from types import SimpleNamespace

import fitz
import numpy as np
import pytest

from app.parsing.image_tables import _grid, recover_image_table
from app.parsing.multirow import recover_multirow
from app.parsing.table_regions import add_diagram_evidence


def _table(page, headers, rows, *, y=40):
    for pos in (40, 70, 196):
        page.draw_line((20, pos), (460, pos))
    for j, text in enumerate(headers):
        page.insert_text((30+104*j, 64), text, fontsize=10)
    return {"type":"table", "id":"t", "page_no":1, "text":"Table 3", "table":[headers, *rows],
            "metadata":{"table_method":"local-model", "bbox":[18, y-2, 462, 198], "table_caption":"Table 3"}}


@pytest.mark.parametrize("error", [None, "off_center", "changed_number", "mismatched_label"])
def test_shared_values_need_centered_baselines_and_repeated_labels(error):
    rows = [["X", "A", "12", "13"], ["", "B", "14", "15"],
            ["Y", "A", "16", ""], ["", "B", "", "17"]]
    with fitz.open() as pdf:
        page = pdf.new_page()
        b = _table(page, ["Part", "Side", "Low", "High"], rows)
        for ri, row in enumerate(rows):
            for ci, value in enumerate(row):
                if not value:
                    continue
                y = 90+24*ri
                if ri >= 2 and ci >= 2:
                    y = 145 if error == "off_center" else 150
                page.insert_text((30+104*ci, y), value, fontsize=10)
        if error == "changed_number":
            rows[-1][-1] = "16"
        if error == "mismatched_label":
            rows[-1][1] = "C"
        result = recover_multirow(b, page, fitz.Rect(b["metadata"]["bbox"]))
        if error:
            assert result is None
            return
        assert result["table"][-1] == ["Y", "A\nB", "16", "17"]
        assert result["shared_rows"] == [dict(row=3, labels=["A", "B"], columns=[2, 3])]


@pytest.mark.parametrize("missing", [False, True])
def test_grouped_heading_requires_precise_underline(missing):
    with fitz.open() as pdf:
        page = pdf.new_page()
        rows = [["A", "1", "2"], ["B", "3", "4"], ["C", "5", "6"]]
        b = _table(page, ["Item", "East", "West"], rows, y=55)
        page.insert_text((177, 50), "Sales", fontsize=9)
        if not missing:
            page.draw_line((121, 55), (315, 55))
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                page.insert_text((30+104*j, 86+i*25), text, fontsize=10)
        result = recover_multirow(b, page, fitz.Rect(b["metadata"]["bbox"]))
        if missing:
            assert result is None
            return
        assert result["table"][0] == ["Item", "Sales / East", "Sales / West"]
        assert result["bbox"][1] < 40


@pytest.mark.parametrize("wrong_marker", [False, True])
def test_superscripts_must_match_note_below_table(wrong_marker):
    with fitz.open() as pdf:
        page = pdf.new_page()
        rows = [["Q1", "2022", "15a"], ["Q2", "2023", "16a"], ["Q3", "2024", "17a"]]
        b = _table(page, ["Period", "Year", "Count"], rows)
        for i, row in enumerate(rows):
            for j, text in enumerate(row):
                page.insert_text((30+104*j, 86+26*i), text.rstrip("a"), fontsize=10)
            page.insert_text((250, 82+26*i), "a", fontsize=6)
        page.insert_text((30, 211), "Note:", fontsize=10)
        page.insert_text((58, 207), "b" if wrong_marker else "a", fontsize=6)
        page.insert_text((64, 211), "estimated", fontsize=10)
        result = recover_multirow(b, page, fitz.Rect(b["metadata"]["bbox"]))
        if wrong_marker:
            assert result is None
        else:
            assert result["table"][1:] == rows
            assert "".join(result["footnote"].split()) == "Note:aestimated"


def test_raster_grid_keeps_vertical_spans_and_photo_positions():
    gray = np.full((400, 400), 255, dtype=np.uint8)
    for x in (5, 105, 285, 395):
        gray[5:397, x:x+2] = 0
    for y in (5, 65, 275, 395):
        gray[y:y+2, 5:397] = 0
    gray[165:167, 105:397] = 0
    gray[76:150, 120:265] = 0
    cells = _grid(gray)
    assert any((r, c, span) == (1, 0, 2) for r, c, span, _, _ in cells)
    assert [(r, c) for r, c, _, _, photo in cells if photo] == [(1, 1)]
    gray[165:167, 5:65] = 0
    assert _grid(gray) == []


def test_raster_ocr_is_separate_from_vector_verification():
    gray = np.full((420, 420), 255, dtype=np.uint8)
    for x in (5, 150, 415):
        gray[5:417, x:x+2] = 0
    for y in (5, 85, 415):
        gray[y:y+2, 5:417] = 0
    gray[110:391, 170:390] = 0
    pix = fitz.Pixmap(fitz.csGRAY, 420, 420, gray.tobytes(), False)
    def ocr(_):
        return SimpleNamespace(boxes=[[(x,y)]*4 for x,y in [(50,40), (220,40), (50,130)]],
                               txts=["SKU","Photo","A"], scores=[.95, .96, .97])
    with fitz.open() as pdf:
        page = pdf.new_page(width=200, height=200)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
        result = recover_image_table(page, page.rect, ocr)
        assert result["table"] == [["SKU","Photo"], ["A","[图像]"]]
        assert result["cells"][-1]["score"] is None
        assert result["cells"][0]["score"] == pytest.approx(.95)


def test_diagram_preserves_boxes_and_does_not_infer_links():
    with fitz.open() as pdf:
        page = pdf.new_page()
        for i, label in enumerate(["Start", "Left", "Right"]):
            page.draw_rect((30, 40+i*60, 140, 70+i*60))
            page.insert_text((40, 60+i*60), label, fontsize=10)
        for y in (99,159):
            page.draw_polyline([(70,y), (67,y-6), (73,y-6), (70,y)], color=None, fill=(0,0,0))
        page.insert_text((30, 230), "Figure 1 Algorithm", fontsize=10)
        meta = dict(bbox=[20,25,200,240], suspected_diagram=True, isolated_diagram=True)
        block = dict(id="b", type="text", page_no=1, metadata=meta)
        add_diagram_evidence({"blocks":[block]}, pdf)
        proof = meta["diagram_evidence"]
        assert [node["text"] for node in proof["nodes"]] == ["Start", "Left", "Right"]
        assert len(proof["arrow_tips"]) == 2
        assert not proof["relationships_verified"]
