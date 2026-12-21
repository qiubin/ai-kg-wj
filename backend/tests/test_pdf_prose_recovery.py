"""Offline tests for PDF source reconciliation and regional OCR."""
import fitz
import pytest

from app.core.config import Settings
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService


def prose(key, page, text, native=False):
    return {"id": key, "type": "text", "page_no": page, "text": text,
            "metadata": {"native_prose": native, "bbox": [30, 40, 410, 68]}}


def document(original, rebuilt):
    return {"quality": {"source_page_count": 1, "coverage_ratio": 1},
            "blocks": [prose("b1", 1, original)],
            "source_pdf": {"sha256": "abc", "pages": [
                {"page_no": 1, "reading_blocks": [prose("n1", 1, rebuilt, True)]}]}}


@pytest.mark.parametrize("original,rebuilt", [
    ("Threshold ≥ 2.5 mg", "Threshold ≤ 25 mg"),
    ("The target limit is 1.5 mg.", "The target limit is 15 mg."),
    ("≤5 mg", "≥5 mg"), ("成人限量 3 mg。", "成人限量 3 g。"),
    ("此时不推荐应用方案甲。", "此时推荐应用方案甲。"),
    ("此时推荐应用方案甲。", "此时不推荐应用方案甲。"),
    ("The item is not included.", "The item is included."),
    ("上限为 50%。", "上限为 50。"),
])
def test_conflicting_prose_neither_version_can_be_extracted(original, rebuilt):
    doc = document(original, rebuilt)
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert any(original in c.content for c in chunks)
    assert any(rebuilt in c.content for c in chunks)
    assert all(c.metadata.get("extraction_eligible") is False for c in chunks)
    assert doc["quality"]["extraction_blocked"]


def test_reordered_complete_sentences_and_wrapping_are_not_new_content():
    a = "这是一条带有限制的说明，界限为 2.5 mg。"
    b = "第二条说明内容与第一条不同。"
    doc = document(a + b, b + "\n" + a.replace("带有", "带\n有"))
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert not any(c.metadata.get("review_region") for c in chunks)


@pytest.mark.parametrize("y,blocked", [(58, False), (123, True)])
def test_only_decimal_restored_on_matching_source_row_is_accepted(y, blocked):
    doc = document("Limit is 15 mg.", "Limit is 1.5 mg.")
    doc["source_pdf"]["pages"][0]["numeric_marks"] = [
        {"pair": "15", "kind": "dot", "restored": True, "x": 55, "y": y}]
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert doc["quality"]["extraction_blocked"] is blocked
    if not blocked:
        assert [c.content for c in chunks] == ["Limit is 1.5 mg."]


def test_wrapped_unit_and_numbered_heading_do_not_create_conflicts():
    doc = document("4. Evaluation\nThe limit is ≥50 mmHg;", "4.Evaluation\nThe limit is ≥50\nmmHg;")
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert all(c.metadata.get("extraction_eligible", True) for c in chunks)


def test_missing_sentence_without_source_box_stays_isolated():
    kept = "An independently preserved statement."
    doc = document(kept + "\nThis missing statement has no separate source.", kept)
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert sum(kept in c.content for c in chunks) == 1
    assert any("missing statement" in c.content and not c.metadata["extraction_eligible"] for c in chunks)


def test_mixed_pages_with_and_without_boxes_never_duplicate():
    first = "An electronic paragraph that only occurs once in the original."
    second = "Optically recognized line on a separate page."
    for boxes in (True, False):
        doc = document(first, first)
        doc["blocks"].append(prose("b2", 2, second))
        doc["source_pdf"]["pages"].append({"page_no": 2})
        doc["quality"]["source_page_count"] = 2
        if not boxes:
            for block in doc["blocks"]:
                block["metadata"].pop("bbox")
        chunks = ChunkService(Settings()).build_chunks(doc, "sample")
        assert [(c.page_no, c.content) for c in chunks] == [(1, first), (2, second)]


def test_recover_only_independently_grounded_missing_paragraph():
    surviving = "This sentence was kept by the native layout reconstruction."
    extra = "Another paragraph present in a separately located text block."
    doc = document(surviving, surviving)
    omitted = prose("b2", 1, extra)
    omitted["metadata"]["bbox"] = [30, 90, 410, 118]
    doc["blocks"].append(omitted)
    doc["source_pdf"]["pages"][0]["text_blocks"] = [
        {"text": b["text"], "bbox": b["metadata"]["bbox"]} for b in doc["blocks"]]
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert sum(extra in c.content and c.metadata.get("extraction_eligible") is not False for c in chunks) == 1
    assert sum(surviving in c.content for c in chunks) == 1


@pytest.mark.parametrize("intro_lines,right_offset,short_first", [
    (10, 0, False),
    (10, -1, False),
    (10, 0, True),
    (4, 0, False),
])
def test_mixed_page_preserves_intro_then_column_order(intro_lines, right_offset, short_first):
    from app.parsing.native_prose import native_reading_blocks

    intro = [f"Introduction {i} long text covering the full width of the page for context."
             for i in range(intro_lines)]
    left = [f"Left {i} clinical details and treatment context." for i in range(6)]
    right = [f"Right {i} important update and clinical context." for i in range(6)]
    if short_first:
        right[0] = "Right 0"
    with fitz.open() as pdf:
        page = pdf.new_page(width=600, height=800)
        for i, line in enumerate(intro):
            page.insert_text((35, 40 + i * 18), line)
        page.insert_text((340, 250), "Prior citation")
        for i in range(6):
            page.insert_text((35, 300 + i * 18), left[i])
            page.insert_text((330, 300 + i * 18 + right_offset), right[i])
        blocks = native_reading_blocks(page, [], source={})
    assert [b["text"] for b in blocks] == [*intro, "Prior citation", *left, *right]
