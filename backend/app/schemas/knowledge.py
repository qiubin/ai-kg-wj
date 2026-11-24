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
    pack_id: str | None = None
    # 前端 extractGraph 一直发送该字段；b6d3119 起 API 不再透传，
    # 而服务层签名要求必填 → TypeError → 500。字段可选，缺省走通用知识。
    knowledge_type: str | None = None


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
    pack_id: str | None = None
    template_schema_hash: str | None = None
    template_status: str | None = None
    template_outdated: bool = False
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
    merged_knowledge_items: list[dict[str, Any]] = Field(default_factory=list)
    sync_stats: dict[str, Any] = Field(default_factory=dict)


class GraphMergeRequest(BaseModel):
    """人工合并同类型节点：source 并入 target（target 为主名称）。"""

    source_id: str
    target_id: str
    # 同时把 source 名称写入字典镜像同义词（target 有标准码时生效），
    # 下一篇文档抽取期即自动归并
    also_dict_synonym: bool = False

class KnowledgeReviewRequest(BaseModel):
    doc_id: str
    item_ids: list[str] | None = None  # If None, applies to all pending for the doc.


class RuleSourceBackfillRequest(BaseModel):
    doc_id: str
    rule_ids: list[str] | None = None
    class_id: str | None = None
    overwrite: bool = False


class RuleSourceBackfillResponse(BaseModel):
    status: str
    message: str
    total: int
    updated: int
    skipped: int
    failed: list[dict[str, Any]]
    field_counts: dict[str, int]


class KnowledgeSyncRequest(BaseModel):
    """知识数据同步到业务库 zycdss.k_knowledge 的请求。"""

    item_ids: list[str] | None = None  # 指定条目；缺省按 doc_id 或全部
    doc_id: str | None = None
    dry_run: bool = False


class GraphSyncRequest(BaseModel):
    """图谱数据同步到业务库 neo4j_node / neo4j_relationship 的请求。"""

    node_ids: list[str] | None = None  # 指定节点；缺省按 doc_id 或全部 active
    doc_id: str | None = None
    dry_run: bool = False


class KnowledgeSyncResponse(BaseModel):
    target: str
    batch_id: str | None = None
    status: str
    message: str
    total: int
    inserted: int
    updated: int
    skipped: int
    failed: list[dict[str, Any]] = Field(default_factory=list)
    preview: list[dict[str, Any]] = Field(default_factory=list)


class GraphSyncResponse(BaseModel):
    target: str
    batch_id: str | None = None
    status: str
    message: str
    total_nodes: int
    inserted_nodes: int
    updated_nodes: int
    total_relationships: int
    inserted_relationships: int
    updated_relationships: int
    failed: list[dict[str, Any]] = Field(default_factory=list)
    preview: dict[str, Any] = Field(default_factory=dict)
    term_center_refreshed: bool | None = None


class KnowledgeItemUpdate(BaseModel):
    title: str | None = None
    content: dict[str, Any] | None = None


class KgNodeUpdate(BaseModel):
    name: str | None = None
    label: str | None = None
    code: str | None = None
    properties: dict[str, Any] | None = None
    status: str | None = None


class KgRelationshipUpdate(BaseModel):
    relation_name: str | None = None
    relation_type: str | None = None
    properties: dict[str, Any] | None = None
    status: str | None = None


class KgRelationshipCreate(BaseModel):
    doc_id: str | None = None
    start_node_id: str
    start_node_name: str
    end_node_id: str
    end_node_name: str
    relation_type: str
    relation_name: str
    properties: dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"


class AiReviewRequest(BaseModel):
    doc_id: str
    node_limit: int = 50
    rel_limit: int = 50
    # True 时自动按批循环预审完该文档所有尚未预审（或陈旧）的 pending 条目
    review_all: bool = False
    only_unreviewed: bool = False
    max_rounds: int = 20


class ResolveExamBasisRequest(BaseModel):
    """审核页一键补 ExamBasis 本地所见字典并触发当前文档重挂码激活。"""

    mode: str = "new"  # new | alias
    canonical_name: str | None = None
    canonical_code: str | None = None
    aliases: list[str] = Field(default_factory=list)
    target_term_id: str | None = None
    activate: bool = True


class KgReviewBatchRequest(BaseModel):
    """批量审核：人审（ids/doc_id）或采纳 AI 建议（only_ai_verdict）。"""

    action: str  # approve | reject
    doc_id: str | None = None
    node_ids: list[str] | None = None
    rel_ids: list[str] | None = None
    only_ai_verdict: str | None = None  # approve | reject | uncertain


class KgAiAdoptRollbackRequest(BaseModel):
    """回滚 AI 采纳：不传任何范围则回滚全部 AI 血缘的 active 行。"""

    doc_id: str | None = None
    node_ids: list[str] | None = None
    rel_ids: list[str] | None = None
    # Oracle 长期不可用时的运维出口：跳过业务库失效先回滚本地，
    # 由 reconcile 脚本兜底。默认 False（失效优先，失败可重试）。
    force: bool = False
