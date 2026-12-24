from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_document_service
from app.api.documents import router


def source_client(upload_dir, file_path, *, missing=False):
    def get_document(doc_id):
        if missing:
            raise KeyError(doc_id)
        return {"file_path": str(file_path), "filename": "原文" + file_path.suffix}

    service = SimpleNamespace(
        get_document=get_document,
        _resolve_path=lambda raw: Path(raw),
        settings=SimpleNamespace(upload_dir=upload_dir),
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_document_service] = lambda: service
    return TestClient(app)


def test_source_serves_pdf_inline_and_other_files_as_downloads(tmp_path):
    for suffix, disposition in [(".pdf", "inline"), (".docx", "attachment")]:
        source = tmp_path / ("source" + suffix)
        source.write_bytes(b"source contents")
        response = source_client(tmp_path, source).get("/documents/doc_1/source")
        assert response.status_code == 200
        assert response.content == b"source contents"
        assert response.headers["content-disposition"].startswith(disposition)
        if suffix == ".pdf":
            assert response.headers["content-type"] == "application/pdf"


@pytest.mark.parametrize("case", ["unknown", "missing_file", "outside_uploads"])
def test_source_returns_404_for_unavailable_or_outside_files(tmp_path, case):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    source = (tmp_path if case == "outside_uploads" else uploads) / "source.pdf"
    if case != "missing_file":
        source.write_bytes(b"source")
    response = source_client(uploads, source, missing=case == "unknown").get("/documents/doc_1/source")
    assert response.status_code == 404
