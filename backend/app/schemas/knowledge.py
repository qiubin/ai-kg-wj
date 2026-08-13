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
    doc_id: str | None = None
    doc_ids: list[str] = Field(default_factory=list)
    knowledge_template_id: str | None = None
    graph_template_id: str | None = None
    knowledge_type: str = "9999"


class ExtractResponse(BaseModel):
    """Response of submitting an extraction job (runs in the background)."""
    job_id: str
    status: str
    knowledge_count: int = 0
    section_count: int = 0
    node_count: int = 0
    relationship_count: int = 0
    indexed_count: int = 0
    reused: bool | None = None


class JobOut(BaseModel):
    id: str
    doc_id: str
    doc_ids: list[str] = Field(default_factory=list)
    knowledge_template_id: str | None = None
    graph_template_id: str | None = None
    knowledge_type: str = "9999"
    status: str
    message: str | None = None
    progress: int = 0
    created_at: str
    updated_at: str


class GeneratedDataResponse(BaseModel):
    knowledge_items: list[dict[str, Any]]
    knowledge_sections: list[dict[str, Any]]
    kg_nodes: list[dict[str, Any]]
    kg_relationships: list[dict[str, Any]]
    kg_pending_nodes: list[dict[str, Any]] = Field(default_factory=list)
    kg_pending_relationships: list[dict[str, Any]] = Field(default_factory=list)
    merged_knowledge_items: list[dict[str, Any]] = Field(default_factory=list)


class GraphReviewRequest(BaseModel):
    doc_id: str
    node_ids: list[str] | None = None  # If None, applies to all pending for the doc.


class RuleSourceBackfillRequest(BaseModel):
    doc_id: str
    rule_ids: list[str] | None = None
    class_id: str | None = None


class RuleSourceBackfillResponse(BaseModel):
    status: str
    message: str
    total: int
    updated: int
    skipped: int
    failed: list[dict[str, Any]]
    field_counts: dict[str, int]
