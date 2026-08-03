from pydantic import BaseModel, Field


class DocumentOut(BaseModel):
    id: str
    filename: str
    title: str
    mime_type: str | None = None
    status: str
    file_path: str
    parsed_path: str | None = None
    error: str | None = None
    created_at: str
    updated_at: str
    chunk_count: int = 0


class ChunkOut(BaseModel):
    id: str
    doc_id: str
    doc_title: str
    content: str
    page_no: int | None = None
    section_title: str | None = None
    chunk_index: int
    metadata: dict = Field(default_factory=dict)
    created_at: str


class ParseResult(BaseModel):
    doc_id: str
    status: str
    chunk_count: int


class IndexResult(BaseModel):
    doc_id: str
    status: str
    indexed_count: int


class ChunkListOut(BaseModel):
    total: int
    items: list[ChunkOut]
