"""Exercise the regional OCR workflow without loading model weights."""
from unittest.mock import patch

import fitz
import pytest

from app.core.config import Settings
from app.parsing.router import ParseRouter
from app.services.chunk_service import ChunkService

BODY = "This paragraph remains searchable regardless of the scanned note below."
NOTE = "Exception: do not include the second group."


def run_mixed_page(tmp_path, reads, enabled=True):
    settings = Settings(_env_file=None, data_dir=tmp_path, parsed_dir=tmp_path / "parsed",
                        parser_ocr_enabled=enabled)
    path = tmp_path / "mixed.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        for i in range(7):
            page.insert_text((50, 50 + i*20), f"{i} {BODY}")
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 420, 270), False)
        pix.clear_with(240)
        page.insert_image(fitz.Rect(50, 200, 470, 470), pixmap=pix)
        pdf.save(path)
    with patch("app.parsing.image_prose._read", side_effect=reads) as mock:
        result = ParseRouter(settings).parse(path)
        assert mock.call_count == (len(reads) if enabled else 0)
    chunks = ChunkService(settings).build_chunks(result, "sample")
    assert any(BODY in c.content and c.metadata.get("extraction_eligible", True) for c in chunks)
    return result, chunks


def reading(text=NOTE, score=.99):
    return [(text, score, [55, 230, 408, 245])]


def test_ocr_reads_insert_once_on_text_rich_pdf(tmp_path):
    result, chunks = run_mixed_page(tmp_path, [reading(), reading()])
    note, = [c for c in chunks if NOTE in c.content]
    assert note.metadata["image_prose"] and note.metadata.get("extraction_eligible", True)
    assert note.metadata["bboxes"][0]["page_no"] == 1
    assert result["source_pdf"]["pages"][0]["image_prose"][0]["text"] == NOTE


@pytest.mark.parametrize("reads", [
    [reading(), reading(NOTE.replace("not ", ""))],
    [reading(score=.50), reading()],
    [reading(), []],
    [reading() + reading("Column B"), reading() + reading("Column B")],
    [RuntimeError("OCR unavailable")],
])
def test_unverified_images_do_not_enter_extraction(tmp_path, reads):
    result, chunks = run_mixed_page(tmp_path, reads)
    note, = [c for c in chunks if c.metadata.get("review_region") == "image_ocr_uncertain"]
    assert not note.metadata["extraction_eligible"]
    assert result["quality"]["extraction_scope"]["mode"] == "partial"


def test_disabling_ocr_does_not_load_region_recognizer(tmp_path):
    result, _ = run_mixed_page(tmp_path, [], enabled=False)
    assert not result["source_pdf"]["pages"][0].get("image_prose")
