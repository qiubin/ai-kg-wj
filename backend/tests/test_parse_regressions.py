"""Regression checks for unattended parsing and selective page retries."""
from types import SimpleNamespace

import docx
import fitz
import pandas as pd
import pytest
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from app.core.config import Settings
from app.parsing import router
from app.parsing.base import ParseBlock, ParseResult, normalize_noise
from app.parsing.docling_engine import DoclingEngine, EmptyConversionError
from app.parsing.docx_engine import DocxEngine
from app.parsing.router import ParseRouter


@pytest.fixture
def parser(tmp_path):
    return ParseRouter(Settings(_env_file=None, data_dir=tmp_path, parsed_dir=tmp_path / "parsed",
                                sqlite_path=tmp_path / "test.db", upload_dir=tmp_path / "uploads",
                                parser_ocr_enabled=True))


@pytest.mark.parametrize("caption", ["表1 2型糖尿病", "图 3 5年随访", "表1\n2型糖尿病", "Table 1 2 groups"])
def test_caption_digits(caption):
    assert normalize_noise(normalize_noise(caption)) == caption
    assert normalize_noise("2 0 2 4 年超过8\n0多万人") == "2024 年超过80多万人"


def test_table_headers_and_missing_values(tmp_path):
    engine = DoclingEngine(tmp_path / "doc.pdf")
    df = pd.DataFrame([["甲", float("nan")], [None, 0], ["乙", pd.NA]], columns=["项目", "值"])
    item = SimpleNamespace(export_to_dataframe=lambda: df)
    assert engine._table_to_matrix(item) == [["项目", "值"], ["甲", ""], ["", "0"], ["乙", ""]]
    df.columns = pd.RangeIndex(2)
    assert engine._table_to_matrix(item) == [["甲", ""], ["", "0"], ["乙", ""]]


def test_word_accepted_view_and_notes(tmp_path):
    document = docx.Document()
    p = document.add_paragraph("开头")
    ns = nsdecls("w")
    for tag, text in [("hyperlink", "链接"), ("ins", "新增"), ("del", "删除"),
                      ("moveFrom", "移出"), ("moveTo", "移入")]:
        p._p.append(parse_xml(f'<w:{tag} {ns}><w:r><w:t>{text}</w:t></w:r></w:{tag}>'))
    for name, rel in (("footnote", RT.FOOTNOTES), ("endnote", RT.ENDNOTES)):
        p.add_run()._r.append(parse_xml(f'<w:{name}Reference {ns} w:id="2"/>'))
        xml = f"""<w:{name}s {ns}>
            <w:{name} w:id="1"><w:p><w:r><w:t>未引用</w:t></w:r></w:p></w:{name}>
            <w:{name} w:id="2"><w:p><w:r><w:t>限定条件</w:t></w:r></w:p></w:{name}>
        </w:{name}s>"""
        part = Part(PackURI(f"/word/{name}s.xml"),
                    f"application/vnd.openxmlformats-officedocument.wordprocessingml.{name}s+xml",
                    xml.encode(), document.part.package)
        document.part.relate_to(part, rel)
    p._p.addnext(parse_xml(f"""<w:sdt {ns}><w:sdtContent><w:p>
        <w:hyperlink><w:r><w:t>控件内容</w:t></w:r></w:hyperlink>
        </w:p></w:sdtContent></w:sdt>"""))
    table = document.add_table(rows=2, cols=1)
    table.cell(0, 0).paragraphs[0]._p.append(parse_xml(
        f'<w:ins {ns}><w:r><w:t>有效单元格</w:t></w:r></w:ins>'))
    table.cell(1, 0).text = "已删除行"
    table.rows[1]._tr.get_or_add_trPr().append(parse_xml(f'<w:del {ns}/>'))
    path = tmp_path / "sample.docx"
    document.save(path)
    before = path.read_bytes()
    result = DocxEngine(path).parse()
    assert result.blocks[0].text == "开头链接新增移入〔脚注2：限定条件〕〔尾注2：限定条件〕"
    assert result.blocks[1].text == "控件内容"
    assert result.blocks[2].table == [["有效单元格"]]
    assert path.read_bytes() == before


def test_word_cache_tracks_engine(parser, tmp_path, monkeypatch):
    path = tmp_path / "doc.docx"
    before = parser._cache_profile(path)
    monkeypatch.setattr(router, "docx_code_version", lambda: "next")
    assert parser._cache_profile(path) != before


def _pdf(tmp_path, pages):
    path = tmp_path / "scan.pdf"
    with fitz.open() as pdf:
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 200), False)
        pix.clear_with(220)
        for _ in range(pages):
            page = pdf.new_page()
            page.insert_image(page.rect, pixmap=pix)
        pdf.save(path)
    return path


def test_overlapping_page_keeps_matrix_and_single_prose(parser, tmp_path, monkeypatch):
    path = _pdf(tmp_path, 2)
    matrix = ParseBlock("table", page_no=2, table=[["名称", "值"], ["甲", "3"]],
                        metadata={"bbox": [10, 100, 220, 160]})
    base = ParseResult("guide", [
        ParseBlock("text", "前页"), ParseBlock("text", "左栏 第一段", page_no=2), matrix,
        ParseBlock("text", "右栏", page_no=2), ParseBlock("text", "表下注释", page_no=2),
    ], path.name, "fitz-text", metadata={"source_page_count": 2, "failed_pages": [2]})
    retry = ParseResult("guide", [
        ParseBlock("text", "左栏", metadata={"bbox": [10, 40, 180, 50]}),
        ParseBlock("text", "第一段", metadata={"bbox": [10, 52, 180, 65]}),
        ParseBlock("table", table=[["同一表格"]], metadata={"bbox": [10, 99, 220, 161]}),
        ParseBlock("text", "甲3", metadata={"bbox": [12, 122, 110, 133]}),
        ParseBlock("text", "右栏", metadata={"bbox": [280, 10, 430, 20]}),
        ParseBlock("table", table=[["另一张表"]], metadata={"bbox": [280, 100, 430, 160]}),
    ], path.name, "docling")
    monkeypatch.setattr(DoclingEngine, "parse", lambda self: retry)
    result, _ = parser._retry_pages_with_docling(path, None, base, [2], ocr=False,
                                                replace=True, keep_pages={2})
    assert [b.text or b.table for b in result.blocks] == [
        "前页", "左栏", "第一段", matrix.table, "右栏", [["另一张表"]], "表下注释"]
    assert result.metadata["failed_pages"] == []
    assert all(b.page_no == 2 for b in result.blocks[1:])


@pytest.mark.parametrize("initial,forced", [("empty", [False, True]), ("weak", [False, True]),
                                             ("readable", [False]), ("explicit", [True])])
def test_auto_scan_ocr_retry(parser, tmp_path, monkeypatch, initial, forced):
    path = _pdf(tmp_path, 1)
    calls = []

    def convert(self):
        assert self.ocr
        calls.append(self.force_full_page_ocr)
        if initial == "empty" and len(calls) == 1:
            raise EmptyConversionError("no blocks")
        text = "扫描件可识别的正文，包含足够的文字用于验证正常识别后无需再次运行。" * 4
        if initial == "weak" and len(calls) == 1:
            text = "xx"
        return ParseResult("guide", [ParseBlock("text", text)], path.name, "docling-ocr",
                           metadata={"source_page_count": 1, "processed_page_count": 1})

    monkeypatch.setattr(DoclingEngine, "parse", convert)
    parser.parse(path, parse_mode="force_ocr" if initial == "explicit" else "auto")
    assert calls == forced


def test_auto_scan_retries_only_unreadable_page(parser, tmp_path, monkeypatch):
    path = _pdf(tmp_path, 2)
    calls = []

    def convert(self):
        with fitz.open(self.file_path) as pdf:
            count = len(pdf)
        calls.append((self.force_full_page_ocr, count))
        text = ("扫描件第一页已经成功识别。" if count == 2 else "第二页经整页识别恢复。") * 10
        return ParseResult("scan", [ParseBlock("text", text)], path.name, "docling-ocr",
                           metadata={"source_page_count": count, "processed_page_count": count,
                                     "empty_pages": [2] if count == 2 else []})

    monkeypatch.setattr(DoclingEngine, "parse", convert)
    data = parser.parse(path)
    assert calls == [(False, 2), (True, 1)]
    assert data["metadata"]["ocr_recovered_pages"] == [2]
    assert "第一页" in data["blocks"][0]["text"]
    assert "第二页" in data["blocks"][1]["text"]


def test_forced_ocr_failure_does_not_loop(parser, tmp_path, monkeypatch):
    calls = []

    def convert(self):
        calls.append(self.force_full_page_ocr)
        raise EmptyConversionError("no blocks")

    monkeypatch.setattr(DoclingEngine, "parse", convert)
    with pytest.raises(EmptyConversionError):
        parser.parse(_pdf(tmp_path, 1))
    assert calls == [False, True]


def test_unknown_numeric_glyph_is_reported_once(monkeypatch, caplog):
    import sys
    from app.parsing.pdf_safety import numeric_marks

    monkeypatch.setitem(sys.modules, "fontTools.ttLib", None)
    trace = [{"dir": (1., 0.), "size": 10, "font": "unknown",
              "chars": [(ord(c), i, (i * 5, 10), ()) for i, c in enumerate("1 2 3")]}]
    marks = numeric_marks(SimpleNamespace(get_texttrace=lambda: trace))
    assert [mark["kind"] for mark in marks] == ["unknown", "unknown"]
    assert caplog.text.count("numeric glyph verification unavailable") == 1
