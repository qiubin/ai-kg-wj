from pydantic import BaseModel, Field


class CrawlerTaskCreate(BaseModel):
    name: str
    urls: list[str] = Field(..., min_length=1)


class CrawlerTaskOut(BaseModel):
    id: str
    name: str
    urls: list[str]
    status: str
    total_urls: int
    crawled_count: int
    failed_count: int
    message: str | None = None
    created_at: str
    updated_at: str


class CrawlerResultOut(BaseModel):
    id: str
    task_id: str
    url: str
    title: str
    content_preview: str = ""
    doc_id: str | None = None
    status: str
    error: str | None = None
    created_at: str
