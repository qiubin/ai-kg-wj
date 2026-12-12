"""Regression cases for unshaded PDF tables, unrelated to the clinical corpus."""
from copy import deepcopy

import fitz
import pytest

from app.core.config import Settings
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.parsing.three_rule_tables import recover_three_rule_matrix
from app.services.chunk_service import ChunkDraft, ChunkService


def _sample(tmp_path, headers, rows, entries, *, scale=1, rules=(40, 65, 190)):
    path = tmp_path / "orders.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=510*scale, height=240*scale)
        for y in rules:
            page.draw_line((20*scale, y*scale), (480*scale, y*scale))
        page.insert_text((35*scale, 31*scale), "Table 8 Orders", fontsize=10*scale)
        for x, y, text in headers + entries:
            page.insert_text((x*scale, y*scale), text, fontsize=10*scale)
        pdf.save(path)
    meta = dict(bbox=[20*scale-2, 40*scale-3, 480*scale+2, 190*scale+3],
                table_method="local-model", table_caption="Table 8 Orders")
    return path, dict(type="table", text="Table 8 Orders", page_no=1, id="t", metadata=meta, table=deepcopy(rows))


def _recover(path, block):
    with fitz.open(path) as pdf:
        return recover_three_rule_matrix(block, pdf[0], fitz.Rect(block["metadata"]["bbox"]))


@pytest.mark.parametrize("scale", [.8, 1, 1.6])
def test_missing_heading_requires_complete_matching_body(tmp_path, scale):
    headers = [(32, 56, "Item"), (185, 56, "Q1"), (340, 56, "Q2")]
    rows = [["Item", "", "Q2"], ["A", "70.5", "80"], ["B", "90", "100"]]
    entries = [(32+154*j, 90+i*24, value) for i, row in enumerate(rows[1:]) for j, value in enumerate(row)]
    path, block = _sample(tmp_path, headers, rows, entries, scale=scale)
    result = _recover(path, block)
    assert result["table"] == [["Item", "Q1", "Q2"], *rows[1:]]
    block["table"][1][1] = "705"
    assert _recover(path, block) is None


def _lists(tmp_path, *, second="(2)", indent=12, extra_rule=False, equal=False):
    headers = [(34, 55, "Packing"), (270, 55, "Shipping")]
    rows = [["Packing", "Shipping"], ["(1) first", "(1) red"], ["", "(2) blue"], ["(2) last", ""]]
    body = [(32, 86, "(1) first"), (32+indent, 104, "line"), (32, 122, second+" last"),
            (260, 86, "(1) red"), (260, 104, "(2) blue")]
    if not equal:
        body.append((260, 143, "(3) green"))
    return _sample(tmp_path, headers, rows, body, rules=(40, 65, 114, 190) if extra_rule else (40, 65, 190))


def test_independent_lists_keep_source_order_and_per_item_evidence(tmp_path):
    path, block = _lists(tmp_path)
    original = deepcopy(block["table"])
    parsed = dict(blocks=[block], quality=dict(coverage_ratio=1, source_page_count=1))
    for _ in range(2):
        attach_source_evidence(parsed, path)
        assert not annotate_parse_issues(parsed)
        assert block["table"] == [original[0], ["(1) first\nline\n(2) last", "(1) red\n(2) blue\n(3) green"]]
        meta = block["metadata"]
        assert meta["original_table"] == original and meta["native_grid_verified"]
        cells = meta["native_matrix"]["cells"]
        assert [(c["column"], c["item_index"]) for c in cells] == [(0, 0), (0, 1), (1, 0), (1, 1), (1, 2)]
        assert cells[0]["bbox"][3] < cells[1]["bbox"][1]
        chunk, = ChunkService(Settings(_env_file=None)).build_chunks(parsed, "book")
        assert "(1) first line (2) last\t(1) red (2) blue (3) green" in chunk.content


@pytest.mark.parametrize("problem", [{"second":"(3)"}, {"indent":0}, {"extra_rule":True}, {"equal":True}])
def test_do_not_invent_list_relationships(tmp_path, problem):
    path, block = _lists(tmp_path, **problem)
    assert _recover(path, block) is None


def test_grouped_units_require_two_matching_numbers_per_row(tmp_path):
    headers = [(30, 55, "Group"), (146, 55, "Unit"), (256, 55, "Low"), (370, 55, "High")]
    source = [["A", "mm", "<3", ">6"], ["", "cm", "<1", ">2"], ["B", "mm", "<6", ">7"]]
    body = [(30+114*j, 90+i*25, v) for i, row in enumerate(source) for j, v in enumerate(row) if v]
    rows = [[h[2] for h in headers], ["Amm", "", "<3", ">6"], *source[1:]]
    path, block = _sample(tmp_path, headers, rows, body)
    assert _recover(path, block)["table"][1:] == source
    block["table"][2][-1] = "<2"
    assert _recover(path, block) is None


def test_wrapped_thresholds_keep_operators_and_groups(tmp_path):
    headers = [(32, 55, "Item"), (177, 55, "Type"), (320, 55, "Limit")]
    rows = [["Item", "Type", "Limit"], ["A", "day", "3"], ["", "night", "5"]]
    body = [(32, 85, "A"), (177, 85, "day"), (320, 85, "value<"), (320, 103, "3"),
            (177, 122, "night"), (320, 122, "value>"), (320, 140, "5")]
    path, block = _sample(tmp_path, headers, rows, body)
    assert _recover(path, block)["table"][1:] == [["A", "day", "value<\n3"], ["", "night", "value>\n5"]]
    path, block = _sample(tmp_path, headers, rows, body[:-1])
    assert _recover(path, block) is None


def test_duplicate_heading_keeps_table_marker_and_both_sources():
    service = ChunkService(Settings(_env_file=None))
    heading = ChunkDraft("Table 8 Orders", 1, "Orders", metadata=dict(heading_only=True, block_ids=["h"]))
    table = ChunkDraft("[TABLE] Table 8 Orders\nA\tB", 1, "Orders", "table",
                       dict(table_caption="Table 8 Orders", block_id="t"))
    merged, = service._merge_small_fragments([heading, table])
    assert merged.content == "[TABLE] Table 8 Orders\nA\tB"
    assert merged.metadata["block_ids"] == ["t", "h"]


@pytest.mark.parametrize("missing", [False, True])
def test_parallel_tables_need_independent_headings_and_complete_geometry(tmp_path, missing):
    from app.parsing.three_rule_tables import detect_parallel_tables

    path = tmp_path/"parallel.pdf"
    captions = []
    with fitz.open() as pdf:
        page = pdf.new_page(width=640, height=260)
        for i, left in enumerate((20, 340)):
            label = f"Table {i+1} Inventory"
            page.insert_text((left+10, 40), label, fontsize=9)
            captions.append((left+10, 31, left+115, 42, label))
            for y in (48, 70, 170+20*i):
                if missing and i and y > 70:
                    continue
                page.draw_line((left, y), (left+280, y))
            for r, row in enumerate([["Stock", "East", "West"], ["A", "10", "20"],
                                     ["B", "15", "25"], ["C", "11", "21"]]):
                for j, value in enumerate(row):
                    page.insert_text((left+10+94*j, 63+25*r), value, fontsize=9)
        pdf.save(path)
    with fitz.open(path) as pdf:
        tables = detect_parallel_tables(pdf[0], captions)
    if missing:
        assert tables == []
        return
    assert len(tables) == 2
    assert tables[0]["rect"][2] < tables[1]["rect"][0]
    assert tables[1]["matrix"][2] == ["B", "15", "25"]
    assert tables[0]["matrix"][0] == ["Stock", "East", "West"]


@pytest.mark.parametrize("offset,expected", [(0, "Table 1 Annual report"), (25, "Table 1 Annual")])
def test_wrapped_caption_requires_matching_center_and_rule(offset, expected):
    from app.parsing.table_rec import find_caption_lines

    with fitz.open() as pdf:
        page = pdf.new_page()
        page.draw_line((20, 70), (360, 70))
        rows = [dict(x0=100, x1=240, y0=41, y1=52, parts=[(100, "Table 1 Annual")]),
                dict(x0=141+offset, x1=199+offset, y0=54, y1=66, parts=[(141+offset, "report")])]
        result = find_caption_lines(page, rows)
        assert "".join(result[0][-1].split()) == "".join(expected.split())


def test_parallel_tables_leave_too_few_prose_lines_for_a_simple_line_count():
    from app.parsing.native_prose import native_reading_blocks

    with fitz.open() as pdf:
        page = pdf.new_page(width=600, height=600)
        page.insert_text((30, 435), "Left start")
        page.insert_text((30, 456), "Left end")
        for i in range(6):
            page.insert_text((340, 240+30*i), f"Right {i}")
        blocks = native_reading_blocks(page, [[20, 50, 275, 406], [320, 50, 580, 205]])
        assert [b["text"] for b in blocks] == ["Left start", "Left end", *[f"Right {i}" for i in range(6)]]
