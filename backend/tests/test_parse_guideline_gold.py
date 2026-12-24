"""Local smoke corpus. Run with RUN_GUIDELINE_GOLD=1 and the original PDFs
in data/uploads (or GUIDELINE_GOLD_DIR). Only isolated page copies are parsed.
The source page numbers are 1-based. Assertions target extraction-ready text.
"""
import hashlib
import os
from pathlib import Path

import fitz
import pytest

from app.core.config import Settings
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GUIDELINE_GOLD") != "1", reason="requires local guideline PDFs"
)

THICKNESS = (
    "1a2dc860665d8513e1c4eddf2c70160f6dfd5bfecf168634cbd3d71ac8f2e414", 3,
    ("室壁厚度≥15mm", "HCM患者一级亲属存在不能用其他原因解释的一个或多个左心室心肌节段室壁厚度≥13mm"),
)

HCM_GUIDE = "89622a44b4788af485ea49a37b5a620c302f35d5f1474098568dd1f372f52641"

CASES = [
    ("prevalence", HCM_GUIDE, 3,
     ("HCM在成人中患病率为1∶500", "HCM患病率约为80/100000")),
    ("grading", "6605420ffbdd9d1d2a635024a25427bc5ededcf05f3f129ae1346613179739b8", 3,
     ("表1推荐类别证据水平的分级及定义",)),
    ("pressure", "cd0db24262e75c6a1016f2dc1c16922a3c74fe59166b3fdcaaba7e9cae968860", 11,
     ("未使用降压药", "非同日3次测量诊室血压≥140/90mmHg", "家庭血压≥135/85mmHg", "24h动态血压≥130/80mmHg")),
    ("thickness", *THICKNESS),
    ("thickness-scan", *THICKNESS),
    ("intro-order", HCM_GUIDE, 1,
     ("可能是第一个基于病因与发病机制进行精准治疗的心血管病",)),
    ("adult-definition", HCM_GUIDE, 2,
     ("左心室舒张末期任意部位室壁厚度≥15mm可确诊",
      "致病基因检测阳性者或者遗传受累家系成员检查发现左心室壁厚度≥13mm也可确诊")),
]


@pytest.fixture(scope="module")
def sources():
    default = Path(__file__).resolve().parents[1] / "data" / "uploads"
    root = Path(os.environ.get("GUIDELINE_GOLD_DIR", default))
    files = {}
    for path in root.rglob("*.pdf"):
        with path.open("rb") as stream:
            files[hashlib.file_digest(stream, "sha256").hexdigest()] = path
    return files


@pytest.mark.parametrize("case,digest,page,expected", CASES, ids=[c[0] for c in CASES])
def test_guideline_page(tmp_path, sources, case, digest, page, expected):
    assert digest in sources, f"Missing guideline PDF with sha256 {digest}"
    pdf = tmp_path / "page.pdf"
    with fitz.open(sources[digest]) as source, fitz.open() as sample:
        if case == "thickness-scan":
            # Force real OCR, with no accessible native text layer.
            original = source[page - 1]
            image = sample.new_page(width=original.rect.width, height=original.rect.height)
            image.insert_image(image.rect, pixmap=original.get_pixmap(dpi=180, alpha=False))
            assert not image.get_text().strip()
        else:
            sample.insert_pdf(source, from_page=page - 1, to_page=page - 1)
        sample.save(pdf, deflate=True)
    settings = Settings(_env_file=None, data_dir=tmp_path, parsed_dir=tmp_path / "parsed",
                        sqlite_path=tmp_path / "test.db", upload_dir=tmp_path / "uploads")
    parser = ParseRouter(settings)
    if case == "thickness-scan":
        assert parser._probe_text_layer(pdf)["is_scanned"]
    parsed = parser.parse(pdf)
    chunks = ChunkService(settings).build_chunks(parsed, "guide")
    eligible = [c for c in chunks if c.page_no == 1 and c.metadata.get("extraction_eligible", True)]
    texts = ["".join(c.content.split()) for c in eligible]
    for phrase in expected:
        # A qualifier and its value must be available in a single extraction chunk.
        assert sum(text.count(phrase) for text in texts) == 1, phrase
    if case == "intro-order":
        joined = "".join(texts)
        citation = joined.index("ChineseCirculationJournal,2023")
        left_start = joined.index(expected[0])
        left_end = joined.index("领域长期从事HCM以及相关疾病工作的专家，更新")
        right_start = joined.index("了《中国成人肥厚型心肌病诊断与治疗指南2023》")
        assert citation < left_start < left_end < right_start
    if case == "grading":
        tables = [c for c in eligible if c.content_type == "table"]
        assert len(tables) == 1
        rows = [line.split("\t") for line in tables[0].content.splitlines()]
        pairs = [("".join(cells[0].split()), "".join(cells[-1].split()))
                 for cells in rows if len(cells) >= 2]
        assert any(key == "ⅠCORⅠ" and value.endswith("治疗推荐使用") for key, value in pairs)
        assert any(key == "ⅢCORⅢ" and value.endswith("不推荐使用") for key, value in pairs)
