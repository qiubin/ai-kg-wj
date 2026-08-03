from typing import Any

from pydantic import BaseModel, Field


class TemplateCreate(BaseModel):
    name: str
    template_type: str
    payload: dict[str, Any]


class TemplateOut(BaseModel):
    id: str
    name: str
    template_type: str
    payload: dict[str, Any]
    created_at: str
    updated_at: str


class ExtractRequest(BaseModel):
    doc_id: str
    knowledge_template_id: str | None = None
    graph_template_id: str | None = None
    knowledge_type: str = "9999"


class ExtractResponse(BaseModel):
    job_id: str
    status: str
    knowledge_count: int
    section_count: int
    node_count: int
    relationship_count: int
    indexed_count: int


class GeneratedDataResponse(BaseModel):
    knowledge_items: list[dict[str, Any]]
    knowledge_sections: list[dict[str, Any]]
    kg_nodes: list[dict[str, Any]]
    kg_relationships: list[dict[str, Any]]
    kg_pending_nodes: list[dict[str, Any]] = Field(default_factory=list)
    kg_pending_relationships: list[dict[str, Any]] = Field(default_factory=list)


class GraphReviewRequest(BaseModel):
    doc_id: str
    node_ids: list[str] | None = None  # If None, applies to all pending for the doc.
