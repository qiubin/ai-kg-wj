from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.config import get_settings
from app.db.database import get_db, utc_now
from app.schemas.crawler import CrawlerTaskCreate, CrawlerTaskOut, CrawlerResultOut
from app.services.crawler_service import CrawlerService

router = APIRouter(prefix="/crawler", tags=["crawler"])


def get_crawler_service() -> CrawlerService:
    return CrawlerService(get_db(), get_settings())


@router.post("/tasks", response_model=CrawlerTaskOut)
def create_task(payload: CrawlerTaskCreate, service: CrawlerService = Depends(get_crawler_service)):
    return service.create_task(payload.name, payload.urls)


@router.get("/tasks", response_model=list[CrawlerTaskOut])
def list_tasks(service: CrawlerService = Depends(get_crawler_service)):
    return service.list_tasks()


@router.get("/tasks/{task_id}", response_model=CrawlerTaskOut)
def get_task(task_id: str, service: CrawlerService = Depends(get_crawler_service)):
    try:
        return service.get_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/run", response_model=CrawlerTaskOut)
async def run_task(task_id: str, service: CrawlerService = Depends(get_crawler_service)):
    try:
        return await service.run_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/tasks/{task_id}/results", response_model=list[CrawlerResultOut])
def get_task_results(task_id: str, service: CrawlerService = Depends(get_crawler_service)):
    try:
        service.get_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return service.get_task_results(task_id)


class ImportResultRequest(BaseModel):
    result_ids: list[str]


@router.post("/tasks/{task_id}/import")
def import_results_as_documents(task_id: str, payload: ImportResultRequest, service: CrawlerService = Depends(get_crawler_service)):
    """Convert successful crawler results into documents for knowledge extraction."""
    import uuid

    try:
        service.get_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    db = get_db()
    settings = get_settings()
    imported = 0
    errors = []

    with db.connect() as conn:
        for result_id in payload.result_ids:
            row = conn.execute(
                "SELECT * FROM crawler_results WHERE id = ? AND task_id = ? AND status = 'success'",
                (result_id, task_id),
            ).fetchone()
            if not row:
                errors.append(f"{result_id}: not found or not successful")
                continue

            title = row["title"] or row["url"].split("/")[-1] or "crawled_page"
            content = row["content"]
            if not content or len(content.strip()) < 20:
                errors.append(f"{result_id}: content too short")
                continue

            # Create document record
            doc_id = f"doc_{uuid.uuid4().hex[:12]}"
            now = utc_now()
            file_path = str(settings.upload_dir / f"{doc_id}.txt")

            # Save content as .txt file
            from pathlib import Path
            Path(file_path).write_text(content, encoding="utf-8")

            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, f"{title}.txt", title, "text/plain", "uploaded", file_path, now, now),
            )
            # Link result to document
            conn.execute("UPDATE crawler_results SET doc_id = ? WHERE id = ?", (doc_id, result_id))
            imported += 1

    return {"imported": imported, "errors": errors}
