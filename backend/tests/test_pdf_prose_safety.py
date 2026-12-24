"""Regressions at the actual extraction boundary, not just the router score."""
import fitz
import pytest

from app.core.config import Settings
from app.parsing.diagnostics import attach_source_evidence, annotate_parse_issues
from app.services.chunk_service import ChunkService


def _parse(doc, tmp_path):
    pdf = tmp_path / "sample.pdf"
    doc.save(pdf)
    parsed = {"quality": {"coverage_ratio": 1, "source_page_count": len(doc)}, "blocks": []}
    attach_source_evidence(parsed, pdf)
    annotate_parse_issues(parsed)
    drafts = ChunkService(Settings()).build_chunks(parsed, "test")
    return parsed["quality"], drafts


def _eligible(chunks):
    return "".join(c.content for c in chunks if c.metadata.get("extraction_eligible", True))


def test_caption_and_distant_bottom_rule_cover_table_tail(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((70, 60), "Table 2 Candidate groups")
    for y in (70, 95, 520):
        page.draw_line((45, y), (550, y))
    for y in range(85, 510, 20):
        page.insert_text((55, y), f"Group {y} comparison")
    for y in range(570, 720, 20):
        page.insert_text((55, y), "Normal prose below the table.")
    quality, drafts = _parse(doc, tmp_path)
    assert "Group 505" in "".join(c.content for c in drafts)
    assert "Group 505" not in _eligible(drafts)
    assert "Normal prose" in _eligible(drafts)
    assert quality["needs_review"]


def test_page_break_across_table_keeps_section_and_source_offsets(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((55, 50), "3Diagnostic criteria")
    for y in range(75, 160, 20):
        page.insert_text((55, y), "Continuous prose about the subject")
    page.insert_text((55, 180), "The comparison begins")
    page.insert_text((70, 210), "Table 1 Classifications")
    for y in (220, 240, 660):
        page.draw_line((45, y), (550, y))
    page.insert_text((55, 630), "4. Unrelated table entry")
    page = doc.new_page()
    page.insert_text((55, 50), "and ends on the second page.")
    for y in range(80, 170, 20):
        page.insert_text((55, y), "Additional prose.")
    pdf = tmp_path / "continued.pdf"
    doc.save(pdf)
    parsed = {"blocks": [], "metadata": {"toc": [{"page_no": 1, "title": "3 Diagnostic criteria"}]},
              "quality": {"source_page_count": 2, "coverage_ratio": 1}}
    attach_source_evidence(parsed, pdf)
    annotate_parse_issues(parsed)
    service = ChunkService(Settings())
    for _ in range(2):
        chunks = service.build_chunks(parsed, "test")
        body = next(c for c in chunks if "comparison begins" in c.content)
        assert "begins\nand ends" in body.content
        assert body.metadata["source_page_offsets"] == [[0, 1], [body.content.index("and ends"), 2]]
        assert body.section_title == "3 Diagnostic criteria"
        assert "Unrelated" not in _eligible(chunks)
        assert body.metadata["extraction_eligible"]


def test_glyph_is_restored_only_at_verified_space(monkeypatch):
    from app.parsing.pdf_safety import numeric_marks
    from app.parsing.table_rec import _visual_rows, _row_text
    from types import SimpleNamespace
    from fontTools import ttLib

    # The PDF has two encoded spaces. Exactly one is drawn as a round point.
    glyph = SimpleNamespace(numberOfContours=1, xMin=0, xMax=100, yMin=0, yMax=100,
                            coordinates=[(0,50),(15,15),(50,0),(85,15),(100,50),(85,85),(50,100),(15,85)])
    class Font(dict):
        def getGlyphName(self, gid):
            return gid
    fake = Font(glyf={5: glyph, 1: SimpleNamespace(numberOfContours=0)},
                head=SimpleNamespace(unitsPerEm=1000))
    monkeypatch.setattr(ttLib, "TTFont", lambda _: fake)
    text = "2 7 m/s 3 4"
    chars = [(ord(c), 5 if i == 1 else 1, (i*5, 20), ()) for i,c in enumerate(text)]
    spans = [dict(text=c, origin=(i*5,20), bbox=(i*5,10,i*5+5,22), size=10)
             for i,c in enumerate(text)]
    page = SimpleNamespace(
        get_texttrace=lambda: [dict(chars=chars, font="example", size=10, dir=(1.,0.))],
        get_fonts=lambda: [(1,"ttf","Type0","SUBSET+example")],
        parent=SimpleNamespace(extract_font=lambda _: (None,None,None,b"")),
        get_text=lambda _: {"blocks": [{"lines": [{"spans": spans}]}]},
    )
    marks = numeric_marks(page)
    assert len(marks) == 1
    row, = _visual_rows(page, marks=marks)
    assert _row_text(row).startswith("2.7m/s")
    assert marks[0]["restored"]


def test_cache_profile_tracks_parser_code(tmp_path, monkeypatch):
    from app.parsing import router
    instance = router.ParseRouter(Settings(parsed_dir=tmp_path))
    pdf = tmp_path / "example.pdf"
    before = instance._cache_profile(pdf)
    monkeypatch.setattr(router, "pdf_code_version", lambda: "new-version")
    assert before != instance._cache_profile(pdf)


def test_standalone_framed_figure_is_not_prose(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.draw_rect((50, 250, 540, 550))
    for y in range(280, 490, 40):
        page.draw_rect((70, y-15, 210, y+6), fill=(1, 1, 0))
        page.insert_text((80, y), "Alternative branch")
    page.insert_text((70, 530), "Figure 3 Risk models")
    for y in range(60, 215, 20):
        page.insert_text((55, y), "Normal prose above the figure.")
    quality, drafts = _parse(doc, tmp_path)
    assert "Alternative branch" not in _eligible(drafts)
    assert "Alternative branch" in "".join(c.content for c in drafts)
    assert "Normal prose" in _eligible(drafts)
    assert quality["extraction_scope"]["excluded_chunks"] >= 1


@pytest.mark.parametrize("bad", ["166%", "30 mmH)"])
def test_bad_measurement_in_otherwise_clean_pdf_is_held(tmp_path, bad):
    doc = fitz.open()
    page = doc.new_page()
    for y in range(60, 215, 20):
        page.insert_text((55, y), "Example text for measurement.")
    page.insert_text((55, 235), "The result was " + bad)
    quality, drafts = _parse(doc, tmp_path)
    assert bad in "".join(c.content for c in drafts)
    assert bad not in _eligible(drafts)
    assert quality["needs_review"]
