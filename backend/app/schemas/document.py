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
    # 复查实报：response_model 过滤未声明字段——服务层塞了 dropped_pages
    # 也到不了页面。声明在 Out 模型上，列表/详情才能透出。
    dropped_pages: list[int] | None = None
    source_page_count: int | None = None
    parse_quality: dict | None = None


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


class ChunkListOut(BaseModel):
    total: int
    items: list[ChunkOut]


class ChunkSearchItem(BaseModel):
    chunk_id: str
    doc_id: str
    doc_title: str
    section_title: str = ""
    page_no: int = 0
    chunk_index: int
    content: str
    score: float
    preview: str


class ChunkSearchOut(BaseModel):
    total: int
    items: list[ChunkSearchItem]
