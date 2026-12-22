import { api } from './client';

export interface KnowledgeTemplate {
  id: string;
  name: string;
  template_type: 'knowledge' | 'graph';
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface GraphTemplateGroup {
  id: string;
  name: string;
  /** 包生效的字典 category（含本地 exam_basis）；空 = 纯编辑分组 */
  categories: string[];
  /** 可从业务库一键导入的字典源枚举名（dict_sources.py 口径） */
  dict_sources: string[];
  /** 仅控制后续规则生成，不改变图谱抽取范围 */
  enabled_rule_categories: ('suspected' | 'differential')[];
  /** 抽取入口选包时的默认图谱模板；空则要求显式选模板 */
  default_template_id: string;
  description: string;
  is_builtin?: boolean;
}

export interface PackReadiness {
  group_id: string;
  name: string;
  categories: { category: string; rows: number; ready: boolean }[];
  sources: { code: string; label: string; category: string; imported: boolean }[];
  warnings?: string[];
  default_template_id: string;
}

export interface TemplateClosureClass {
  class_code: string;
  class_name: string;
  is_root: boolean;
  property_count: number;
  category: string;
  dict_code: string;
  dict_name: string;
  source_kind: 'oracle_dict' | 'oracle_knowledge' | 'local_dict' | 'unconfigured';
  sync_mode: 'strict' | 'best_effort' | 'local_alias' | 'none';
  terms: number;
}

export interface TemplateClosurePreview {
  template_id: string;
  template_name: string;
  class_count: number;
  relation_count: number;
  classes: TemplateClosureClass[];
  relations: {
    relation_code: string;
    relation_name: string;
    source_class_code: string;
    target_class_code: string;
  }[];
}

export async function getTemplateClosure(templateId: string): Promise<TemplateClosurePreview> {
  const { data } = await api.get(`/knowledge/templates/${encodeURIComponent(templateId)}/closure`);
  return data;
}

export async function listTemplateGroups(): Promise<GraphTemplateGroup[]> {
  const { data } = await api.get('/knowledge/template-groups');
  return data;
}

export async function createTemplateGroup(
  name: string,
  config?: Partial<Pick<GraphTemplateGroup, 'categories' | 'dict_sources' | 'default_template_id' | 'description' | 'enabled_rule_categories'>>,
): Promise<GraphTemplateGroup> {
  const { data } = await api.post('/knowledge/template-groups', { name, ...config });
  return data;
}

export async function updateTemplateGroup(
  id: string,
  payload: { name?: string } & Partial<Pick<GraphTemplateGroup, 'categories' | 'dict_sources' | 'default_template_id' | 'description' | 'enabled_rule_categories'>>,
): Promise<GraphTemplateGroup> {
  const { data } = await api.put(`/knowledge/template-groups/${id}`, payload);
  return data;
}

export async function getTemplateGroupReadiness(groupId: string): Promise<PackReadiness> {
  const { data } = await api.get(`/knowledge/template-groups/${groupId}/readiness`);
  return data;
}



export interface GeneratedData {
  knowledge_items: any[];
  knowledge_sections: any[];
  kg_nodes: any[];
  kg_relationships: any[];
  merged_knowledge_items?: any[];
  sync_stats?: {
    synced_knowledge_count?: number;
    synced_nodes_count?: number;
    synced_relationships_count?: number;
  };
}

export async function saveKnowledgeTemplate(name: string, templateType: 'knowledge' | 'graph', payload: Record<string, unknown>) {
  const { data } = await api.post('/knowledge/templates', { name, template_type: templateType, payload });
  return data as KnowledgeTemplate;
}

export async function updateKnowledgeTemplate(id: string, name: string, templateType: 'knowledge' | 'graph', payload: Record<string, unknown>) {
  const { data } = await api.put('/knowledge/templates/' + id, { name, template_type: templateType, payload });
  return data as KnowledgeTemplate;
}

export async function deleteKnowledgeTemplate(id: string) {
  const { data } = await api.delete('/knowledge/templates/' + id);
  return data;
}

export async function listKnowledgeTemplates(templateType?: 'knowledge' | 'graph') {
  const { data } = await api.get('/knowledge/templates', { params: templateType ? { template_type: templateType } : {} });
  return data as KnowledgeTemplate[];
}

export async function extractGraph(payload: {
  doc_id?: string;
  doc_ids?: string[];
  graph_template_id?: string;
  /** 知识整包：后端按包默认模板抽取；显式传模板时以模板为准 */
  pack_id?: string;
  /** 可选目标病种聚焦列表（留空按全文开放式抽取） */
  focus_diseases?: string[];
}) {
  const { data } = await api.post('/knowledge/extract', {
    knowledge_type: '9999',
    ...payload,
  });
  return data;
}

export interface ExtractJob {
  id: string;
  doc_id: string;
  doc_ids?: string[];
  knowledge_template_id?: string | null;
  graph_template_id?: string | null;
  pack_id?: string | null;
  focus_diseases?: string[];
  template_schema_hash?: string | null;
  template_status?: 'current' | 'outdated' | 'deleted' | 'unknown';
  template_outdated?: boolean;
  status: 'running' | 'parsing' | 'extracting' | 'success' | 'failed';
  message?: string | null;
  progress?: number;
  created_at: string;
  updated_at: string;
}

export async function listExtractJobs(limit = 20) {
  const { data } = await api.get('/knowledge/extract/jobs', { params: { limit } });
  return data as ExtractJob[];
}

export async function listExtractionHistory(params: {
  page: number; page_size: number; doc_id?: string; status?: ExtractJob['status'];
}, signal?: AbortSignal) {
  const { data } = await api.get('/knowledge/extract/history', { params, signal });
  return data as { items: ExtractJob[]; total: number };
}

interface ExtractionResultItem {
  id: string;
  status: string;
  evidence?: { quote?: string; page_no?: number; mention?: { quote?: string; page_no?: number } } | string[];
  properties?: Record<string, unknown>;
}

export interface ExtractionResult {
  criteria_review?: {
    kind: 'count' | 'context' | 'blocked'
    quote: string
    minimum: number | null
    items: string[]
    chunk_index: number
    page_no: number | null
    page_end?: number
    review_only: true
  }[];
  kind: 'snapshot' | 'current';
  nodes: (ExtractionResultItem & { name: string; label: string })[];
  relations: (ExtractionResultItem & {
    start_node_name: string; end_node_name: string; relation_name: string; relation_type: string;
  })[];
  standards: (ExtractionResultItem & { disease_name: string; item_name: string; judgment_text: string; evidence_text?: string; source_name?: string })[];
  rules: (ExtractionResultItem & { disease_name: string; condition_text: string; evidence_texts: string[] })[];
}

export async function getExtractionResult(jobId: string, docId: string, signal?: AbortSignal) {
  const { data } = await api.get(`/knowledge/extract/jobs/${encodeURIComponent(jobId)}/results`, {
    params: { doc_id: docId }, signal,
  });
  return data as ExtractionResult;
}

export async function getGeneratedKnowledge(pageSize = 2000, includePending = false) {
  const { data } = await api.get('/knowledge/generated', {
    params: { page_size: pageSize, ...(includePending ? { include_pending: true } : {}) },
  });
  return data as GeneratedData;
}

export interface KgNodesCounts {
  all: number;
  active: number;
  pending: number;
  synced: number;
  unsynced: number;
  relationships: number;
  rejected?: number;
  ai_uncertain?: number;
  conflicts?: number;
}

export interface KgLabelCount {
  label: string;
  count: number;
}

export interface KgNodesPage {
  items: any[];
  total: number;
  page: number;
  page_size: number;
  counts: KgNodesCounts;
  label_counts: KgLabelCount[];
}

export interface KgNodeDetailSummary {
  pending_issue_count: number;
  related_nodes_count: number;
  related_nodes_issue_count: number;
  relations_count: number;
  relations_issue_count: number;
  is_disease: boolean;
  disease_code: string;
  standards_count: number;
  rules_count: number;
}

export interface KgNodeDetailResponse {
  node: any;
  summary: KgNodeDetailSummary;
}

export interface KgRelatedNodeLink {
  id: string;
  direction: 'outbound' | 'inbound';
  relation_type: string;
  relation_name: string;
  status: string;
  quality_flags: string[];
  has_issue: boolean;
  issue_flags: string[];
  doc_id?: string | null;
  doc_title?: string;
  evidence_json?: string | null;
}

export interface KgRelatedNodeItem {
  node: any;
  relations: KgRelatedNodeLink[];
  has_hard_issue: boolean;
  hard_issue_flags: string[];
  soft_hint_flags: string[];
  rel_issue_count: number;
  conflict_count: number;
  code: string;
  code_from_dict: boolean;
  filled_prop_count: number;
  score: number;
}

export interface KgRelatedNodesPage {
  items: KgRelatedNodeItem[];
  total: number;
  total_all: number;
  issue_total: number;
  category_counts: KgLabelCount[];
  page: number;
  page_size: number;
}

export interface KgRelationshipOtherNode {
  id: string;
  name: string;
  label: string;
  dict_term_code?: string;
  code?: string;
  code_from_dict?: boolean;
  status?: string;
  is_synced?: boolean;
}

export interface KgNodeRelationshipItem {
  screen_reason?: string;
  support_status?: 'SUPPORTED' | 'PARTIALLY_SUPPORTED' | 'INSUFFICIENT' | 'UNVERIFIED' | 'CONFLICTED' | 'LEGACY';
  usable?: boolean;
  review_token?: string;
  citation_group?: number;
  citation_position?: number;
  citation_count?: number;
  id: string;
  doc_id?: string | null;
  doc_title?: string;
  start_node_id: string;
  start_node_name?: string;
  end_node_id: string;
  end_node_name?: string;
  relation_type: string;
  relation_name?: string;
  relation_display_name: string;
  direction: 'outbound' | 'inbound';
  properties?: Record<string, unknown>;
  evidence_json?: string | null;
  status?: string;
  quality_flags?: string[];
  has_issue: boolean;
  issue_flags: string[];
  is_synced?: boolean;
  other_node?: KgRelationshipOtherNode | null;
}

export interface KgNodeRelationshipsPage {
  literal_total?: number;
  usable_total?: number;
  unsupported_total?: number;
  citation_total?: number | null;
  items: KgNodeRelationshipItem[];
  total: number;
  total_all: number;
  issue_total: number;
  relation_type_counts: { code: string; name: string; count: number }[];
  page: number;
  page_size: number;
}

export async function listKgNodesPage(
  params: {
    page?: number;
    page_size?: number;
    status?: string;
    label?: string;
    doc_id?: string;
    keyword?: string;
    exclude_id?: string;
    include_summary?: boolean;
    ai_verdict?: string;
    unattached_only?: boolean;
  } = {},
  signal?: AbortSignal,
): Promise<KgNodesPage> {
  const { data } = await api.get('/knowledge/kg/nodes', { params, signal });
  return data as KgNodesPage;
}

// ── 专病全景总览、多跳子图与按需邻居扩展（Neo4j 风格交互工作台） ──────────────

export interface DiseaseOverviewStats {
  hop1_nodes: number;
  hop2plus_nodes: number;
  total_nodes: number;
  hop1_edges: number;
  hop2plus_edges: number;
  total_edges: number;
  standards_count: number;
  standards_pending: number;
  rules_count: number;
  rules_pending: number;
  pending_nodes: number;
  pending_edges: number;
  total_pending: number;
  coded_nodes: number;
  codable_nodes: number;
  coded_rate: number | null;
  synced_nodes: number;
  synced_edges: number;
  dimensions: Record<string, number>;
}

export interface DiseaseOverviewItem {
  id: string;
  name: string;
  label: string;
  code: string;
  code_from_dict: boolean;
  status: string;
  is_synced: boolean;
  synced_at?: string | null;
  quality_score?: number | null;
  has_hard_issue: boolean;
  hard_issue_flags: string[];
  conflict_count: number;
  source_doc_ids: string[];
  doc_titles: string[];
  siblings: { id: string; name: string; code: string }[];
  updated_at?: string;
  created_at?: string;
  stats: DiseaseOverviewStats;
}

export interface DiseaseOverviewResponse {
  items: DiseaseOverviewItem[];
  total: number;
  summary: {
    total_diseases: number;
    total_nodes: number;
    total_relationships: number;
    unattached_count: number;
    pending_nodes: number;
    pending_relationships: number;
    pending_standards: number;
    pending_rules: number;
    total_pending: number;
  };
}

export interface SubgraphNode {
  id: string;
  name: string;
  label: string;
  code: string;
  code_from_dict: boolean;
  dict_code?: string;
  dict_name?: string;
  dict_term_code?: string;
  status: string;
  is_synced: boolean;
  synced_at?: string | null;
  quality_score?: number | null;
  score_detail?: unknown;
  score: number;
  properties: Record<string, unknown>;
  evidence_json?: string;
  conflicts: Record<string, { doc_id: string; doc_title: string; doc_year?: number; value: string }[]>;
  sources?: {
    doc_id: string;
    doc_title: string;
    doc_year?: number;
    name?: string;
    dict_term_code?: string;
    properties?: Record<string, unknown>;
    evidence?: Record<string, unknown>;
    quality_score?: number;
    source_section?: string;
    updated_at?: string;
  }[];
  source_doc_ids: string[];
  source_count?: number;
  doc_id?: string | null;
  doc_title?: string;
  quality_flags?: string[] | string;
  has_hard_issue: boolean;
  hard_issue_flags: string[];
  soft_hint_flags: string[];
  conflict_count: number;
  ai_verdict?: string | null;
  ai_reason?: string | null;
  ai_confidence?: number | null;
  depth: number;
  dimension: string;
  out_degree: number;
  total_neighbor_count: number;
  external_neighbor_count: number;
}

export interface SubgraphEdge {
  id: string;
  source: string;
  target: string;
  start_node_id: string;
  end_node_id: string;
  start_node_name?: string;
  end_node_name?: string;
  relation_type: string;
  relation_name: string;
  relation_display_name: string;
  properties: Record<string, unknown>;
  evidence_json?: string | null;
  doc_id?: string | null;
  doc_title?: string;
  status: string;
  is_synced: boolean;
  synced_at?: string | null;
  quality_flags: string[];
  has_issue: boolean;
  issue_flags: string[];
  ai_verdict?: string | null;
  ai_reason?: string | null;
  depth: number;
}

export interface SubgraphStandard {
  id: string;
  edge_id?: string | null;
  doc_id?: string | null;
  disease_code: string;
  disease_name?: string;
  item_kind: string;
  item_code?: string;
  item_name: string;
  judgment: Record<string, unknown>;
  evidence_text?: string;
  source_name?: string;
  reference_range?: string;
  status: string;
  quality_flags?: string[];
  reviewed_by?: string | null;
  human_locked?: number;
  updated_at?: string;
}

export interface SubgraphRule {
  id: string;
  doc_id?: string | null;
  disease_code: string;
  disease_name?: string;
  rule_type: string;
  condition: Record<string, unknown>;
  min_hit?: number;
  source_edge_ids: string[];
  evidence_texts: string[];
  llm_reason?: string;
  test_case?: Record<string, unknown>;
  status: string;
  quality_flags?: string[];
  reviewed_by?: string | null;
  human_locked?: number;
  updated_at?: string;
}

export interface DiseaseSubgraphResponse {
  root_ids: string[];
  root_nodes: SubgraphNode[];
  sibling_diseases: {
    id: string;
    name: string;
    code: string;
    neighbor_count: number;
    included: boolean;
  }[];
  nodes: SubgraphNode[];
  edges: SubgraphEdge[];
  standards: SubgraphStandard[];
  rules: SubgraphRule[];
  summary: {
    total_nodes: number;
    total_edges: number;
    hop1_nodes: number;
    hop2plus_nodes: number;
    hop1_edges: number;
    hop2plus_edges: number;
    pending_nodes: number;
    pending_edges: number;
    standards_count: number;
    standards_pending: number;
    rules_count: number;
    rules_pending: number;
    total_pending: number;
    coded_nodes: number;
    codable_nodes: number;
    coded_rate: number | null;
  };
}

export interface NodeNeighborsGraphResponse {
  center_id: string;
  nodes: SubgraphNode[];
  edges: SubgraphEdge[];
  total_available: number;
  truncated: boolean;
}

export async function listDiseaseOverview(
  params: { keyword?: string; doc_id?: string; status?: string } = {},
  signal?: AbortSignal,
): Promise<DiseaseOverviewResponse> {
  const { data } = await api.get('/knowledge/kg/diseases', { params, signal });
  return data as DiseaseOverviewResponse;
}

export async function getDiseaseSubgraph(
  nodeId: string,
  params: { extra_disease_ids?: string; max_depth?: number } = {},
  signal?: AbortSignal,
): Promise<DiseaseSubgraphResponse> {
  const { data } = await api.get(`/knowledge/kg/diseases/${encodeURIComponent(nodeId)}/subgraph`, {
    params,
    signal,
  });
  return data as DiseaseSubgraphResponse;
}

export async function getNodeNeighborsGraph(
  nodeId: string,
  params: { exclude_ids?: string; limit?: number } = {},
  signal?: AbortSignal,
): Promise<NodeNeighborsGraphResponse> {
  const { data } = await api.get(`/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/neighbors`, {
    params,
    signal,
  });
  return data as NodeNeighborsGraphResponse;
}

export async function getKgNodeDetail(
  nodeId: string,
  signal?: AbortSignal,
): Promise<KgNodeDetailResponse> {
  const { data } = await api.get(`/knowledge/kg/nodes/${encodeURIComponent(nodeId)}`, { signal });
  return data as KgNodeDetailResponse;
}

export async function listKgNodeRelatedNodes(
  nodeId: string,
  params: {
    page?: number;
    page_size?: number;
    scope?: 'all' | 'issues';
    label?: string;
    node_ids?: string;
    keyword?: string;
  } = {},
  signal?: AbortSignal,
): Promise<KgRelatedNodesPage> {
  const { data } = await api.get(
    `/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/related-nodes`,
    { params, signal },
  );
  return data as KgRelatedNodesPage;
}

export async function listKgNodeRelationships(
  nodeId: string,
  params: {
    page?: number;
    page_size?: number;
    scope?: 'all' | 'issues' | 'literal' | 'evidence' | 'usable' | 'unsupported';
    relation_type?: string;
    direction?: 'outbound' | 'inbound';
    relation_id?: string;
    status?: 'active' | 'pending';
    keyword?: string;
  } = {},
  signal?: AbortSignal,
): Promise<KgNodeRelationshipsPage> {
  const { data } = await api.get(
    `/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/relationships`,
    { params, signal },
  );
  return data as KgNodeRelationshipsPage;
}

export interface KgNodeReviewIssue {
  id: string;
  kind: 'node' | 'related_node' | 'relation';
  target_id: string;
  name: string;
  issues: string[];
  property_key: string;
  source: string;
  relation: KgNodeRelationshipItem | null;
}

export async function listKgNodeReviewIssues(
  nodeId: string,
  params: { page: number; page_size: number; kind?: KgNodeReviewIssue['kind']; issue?: string; keyword?: string },
  signal?: AbortSignal,
): Promise<{ items: KgNodeReviewIssue[]; total: number; issue_types: string[] }> {
  const { data } = await api.get(
    `/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/review-issues`,
    { params, signal },
  );
  return data;
}

export async function backfillRuleSources(payload: {
  doc_id: string;
  rule_ids?: string[];
  class_id?: string;
  overwrite?: boolean;
}) {
  const { data } = await api.post('/knowledge/rules/source-backfill', payload);
  return data;
}

export async function approveKnowledgeItems(docId: string, itemIds?: string[]) {
  const { data } = await api.post('/knowledge/items/approve', { doc_id: docId, item_ids: itemIds });
  return data as { approved_items: number };
}
export async function rejectKnowledgeItems(docId: string, itemIds?: string[]) {
  const { data } = await api.post('/knowledge/items/reject', { doc_id: docId, item_ids: itemIds });
  return data as { deleted_items: number; deleted_sections: number };
}

export async function updateKnowledgeItem(itemId: string, payload: { title?: string; content?: Record<string, any> }) {
  const { data } = await api.put('/knowledge/items/' + itemId, payload);
  return data;
}

export async function deleteKnowledgeItem(itemId: string) {
  const { data } = await api.delete('/knowledge/items/' + itemId);
  return data;
}

export interface ResolveKgConflictsResponse {
  processed_nodes: number;
  resolved_properties: number;
  selected_properties: number;
  merged_properties: number;
  unresolved_properties: number;
  failed_nodes: number;
  skipped_reason?: string;
  details: {
    node_id: string;
    name: string;
    selected: number;
    merged: number;
    unresolved: number;
    decisions: Record<string, { decision: string; reason: string; adopted_doc_ids: string[] }>;
  }[];
}

export async function resolveKgConflicts(payload: {
  node_ids?: string[];
  force?: boolean;
} = {}): Promise<ResolveKgConflictsResponse> {
  const { data } = await api.post('/knowledge/kg/resolve-conflicts', payload);
  return data as ResolveKgConflictsResponse;
}

export async function updateKgNode(
  nodeId: string,
  payload: {
    name?: string;
    label?: string;
    code?: string;
    properties?: Record<string, any>;
    status?: string;
    resolved_conflict_keys?: string[];
    adopted_property_sources?: Record<string, string>;
    /** 采纳单节点 AI 核对的属性建议时带上建议的字段键，后端据此记 AI 血缘 */
    ai_adopted_fields?: string[];
  },
) {
  const { data } = await api.put('/knowledge/kg/nodes/' + nodeId, payload);
  return data;
}

export async function deleteKgNode(nodeId: string) {
  const { data } = await api.delete('/knowledge/kg/nodes/' + nodeId);
  return data;
}

export interface GraphMergeResult {
  merged: string;
  into: string;
  canonical: string;
  migrated_relationships: number;
  removed_self_loops: number;
  deduplicated_relationships: number;
  dict_synonym_added: boolean;
}

export async function mergeGraphNodes(
  sourceId: string,
  targetId: string,
  alsoDictSynonym = false,
): Promise<GraphMergeResult> {
  const { data } = await api.post('/knowledge/graph/merge', {
    source_id: sourceId,
    target_id: targetId,
    also_dict_synonym: alsoDictSynonym,
  });
  return data;
}

export async function createKgRelationship(payload: {
  doc_id?: string;
  start_node_id: string;
  start_node_name: string;
  end_node_id: string;
  end_node_name: string;
  relation_type: string;
  relation_name: string;
  properties?: Record<string, any>;
  status?: string;
}) {
  const { data } = await api.post('/knowledge/kg/relationships', payload);
  return data;
}

export async function updateKgRelationship(
  relId: string,
  payload: {
    relation_name?: string;
    relation_type?: string;
    properties?: Record<string, any>;
    status?: string;
    clear_review_flags?: boolean;
    confirm_claim?: number;
    review_token?: string;
  },
) {
  const { data } = await api.put('/knowledge/kg/relationships/' + relId, payload);
  return data;
}

export async function deleteKgRelationship(relId: string) {
  const { data } = await api.delete('/knowledge/kg/relationships/' + relId);
  return data;
}

// ── 业务库同步（需求2 / 需求3）──

export interface KnowledgeSyncResult {
  target: string;
  batch_id?: string | null;
  status: string;
  message: string;
  total: number;
  inserted: number;
  updated: number;
  skipped: number;
  failed: { id: string; title?: string; reason: string }[];
  preview: any[];
}

export interface GraphSyncResult {
  target: string;
  batch_id?: string | null;
  status: string;
  message: string;
  total_nodes: number;
  inserted_nodes: number;
  updated_nodes: number;
  total_relationships: number;
  inserted_relationships: number;
  updated_relationships: number;
  failed: { id: string; name?: string; reason: string }[];
  preview: { nodes?: any[]; relationships?: any[] };
  term_center_refreshed?: boolean | null;
  auto_approved_nodes?: number;
  auto_approved_relationships?: number;
  standards_sync?: {
    target: string;
    total: number;
    inserted: number;
    updated: number;
    invalidated?: number;
    skipped_locked?: number;
    skipped_items?: { id?: string; item?: string; sync_source?: string; reason?: string }[];
    failed?: { id: string; item?: string; reason: string }[];
    status: string;
  } | null;
  rules_sync?: {
    target: string;
    total: number;
    inserted: number;
    updated: number;
    leaves?: number;
    invalidated?: number;
    skipped_locked?: number;
    skipped_items?: { id?: string; disease?: string; sync_source?: string; reason?: string }[];
    failed?: { id: string; disease?: string; reason: string }[];
    status: string;
  } | null;
}

export interface SyncReconcileEntityStats {
  active: number;
  synced: number;
  pending_sync: number;
  outdated_sync: number;
  orphan_mappings: number;
  evidence_blocked?: number;
  blocked_synced?: number;
}

export interface SyncReconcileSummary {
  doc_id?: string | null;
  nodes: SyncReconcileEntityStats;
  relationships: SyncReconcileEntityStats;
  dict_coverage: {
    active_nodes: number;
    coded_nodes: number;
    uncoded_nodes: number;
    coded_rate: number | null;
  };
}

export async function getSyncReconcileSummary(docId?: string) {
  const { data } = await api.get('/knowledge/sync-business/reconcile-summary', {
    params: docId ? { doc_id: docId } : {},
  });
  return data as SyncReconcileSummary;
}

/** 需求2：知识数据同步 -- 结构化知识条目 -> zycdss.k_knowledge */
export async function syncKnowledgeToBusiness(payload: {
  item_ids?: string[];
  doc_id?: string;
  dry_run?: boolean;
}) {
  const { data } = await api.post('/knowledge/sync-business/knowledge', payload);
  return data as KnowledgeSyncResult;
}

/** 需求3：图谱数据同步 -- 图谱节点/关系 + 依据标准与组合规则一并同步 */
export async function syncGraphToBusiness(payload: {
  node_ids?: string[];
  doc_id?: string;
  dry_run?: boolean;
  include_pending?: boolean;
  include_rules?: boolean;
}) {
  const { data } = await api.post('/knowledge/sync-business/graph', {
    include_pending: false,
    include_rules: true,
    ...payload,
  });
  return data as GraphSyncResult;
}

// ── 规则分类配置 & 组合/鉴别规则（generated_rules）────────────────

export type RuleCategory = string;
export type LeafRole = 'MATCH' | 'SUPPORT_TARGET' | 'RULE_OUT_TARGET' | 'SUGGEST_TEST';
export type DiffStatus = 'HIGH_SUSPICION' | 'MUST_RULE_OUT' | 'LOW_LIKELIHOOD' | 'PENDING_CHECK';
export interface EvidenceSourceStats {
  /** 图谱里这条关系一共多少条边 */
  edges_total: number;
  /** 其中已审核入图（active）的 */
  edges_active: number;
  /** 按本分类的入选规则，实际能进候选池的 */
  eligible: number;
  /** 已被非拒绝规则的叶子引用的次数 */
  used_in_rules: number;
}

/** 证据来源 = 疾病图谱模板里的一条关系。未接入引擎的仅登记配置，默认不选。 */
export interface EvidenceSource {
  kind: string;
  label: string;
  relation_type: string;
  target_class?: string | null;
  /** 落到规则叶子上的 item_kind；引擎不支持时为 null */
  leaf_kind?: string | null;
  engine_supported: boolean;
  standard_required?: boolean | null;
  /** 判定方式的说明文字 */
  judgment?: string | null;
  unsupported_reason?: string;
  in_template: boolean;
  available: boolean;
  stats?: EvidenceSourceStats;
}

export interface RuleCategoryConfig {
  category: RuleCategory;
  display_name: string;
  description: string;
  is_builtin?: boolean;
  rule_template?: 'combination' | 'differential';
  enabled_item_kinds: string[];
  available_item_kinds: string[];
  unavailable_item_kinds?: string[];
  /** 来源 key → 中文名 / 元信息 */
  item_kind_labels?: Record<string, string>;
  item_kind_meta?: Record<string, EvidenceSource>;
  /** 各来源的实时统计（按内置入选规则现算） */
  stats?: Record<string, EvidenceSourceStats>;
  /** 鉴别诊断图谱边（DISEASE_HAS_DIFFERENTIAL）实时统计 */
  differential_stats?: {
    edges_total: number;
    edges_active: number;
    eligible: number;
    rules_count: number;
  };
  role_config: Record<string, unknown>;
  constraints: {
    min_leaves?: number;
    max_leaves?: number;
    manual_max_leaves?: number;
    max_rules_per_disease?: number;
    allowed_logic_modes?: ('k_of_n' | 'all_groups')[];
    require_objective_leaf?: boolean;
    default_tiers?: { confirm?: number; early?: number };
    require_human_review_for_must_rule_out?: boolean;
    filter_empty_or_self_edges?: boolean;
    include_suggest_tests?: boolean;
  };
  updated_at?: string;
}

export async function listRuleCategoryConfigs(diseaseCode?: string) {
  const { data } = await api.get('/knowledge/rule-category-configs', {
    params: diseaseCode ? { disease_code: diseaseCode } : undefined,
  });
  return (data?.items || []) as RuleCategoryConfig[];
}

export async function listRuleLeafKinds(diseaseCode?: string) {
  const { data } = await api.get('/knowledge/rule-leaf-kinds', {
    params: diseaseCode ? { disease_code: diseaseCode } : undefined,
  });
  return (data?.items || []) as EvidenceSource[];
}

export async function updateRuleCategoryConfig(
  category: RuleCategory,
  payload: { enabled_item_kinds: string[] },
) {
  const { data } = await api.put(`/knowledge/rule-category-configs/${category}`, payload);
  return data as RuleCategoryConfig;
}

export async function resetRuleCategoryConfig(category: RuleCategory) {
  const { data } = await api.post(`/knowledge/rule-category-configs/${category}/reset`);
  return data as RuleCategoryConfig;
}

export interface UnusedRuleEvidence {
  edge_id: string;
  name: string;
  kind: string;
  status: 'active' | 'pending';
  urgent: boolean;
  sources: { quote: string; title: string }[];
  reason: string;
}

export async function listUnusedRuleEvidence(disease_code: string, rule_category: RuleCategory) {
  const { data } = await api.get('/knowledge/generated-rules/unused-evidence', {
    params: { disease_code, rule_category },
  });
  if (!Array.isArray(data?.items)) throw new Error('当前服务未提供依据列表，请确认后端已更新并重启。');
  return data.items as UnusedRuleEvidence[];
}

export interface GeneratedRuleLeaf {
  source_phrase?: string;
  item_kind?: 'lab' | 'exam' | 'symptom';
  lab_code: string;
  lab_name: string;
  edge_id?: string;
  standard_id?: string | null;
  standard_status?: 'pending' | 'active' | 'rejected' | 'stale';
  group_no?: number;
  leaf_role?: LeafRole;
  judgment?: StandardJudgment;
  judgment_text?: string;
  reference_range?: string;
  evidence_text?: string;
  source_name?: string;
}

export interface GeneratedRule {
  id: string;
  doc_id?: string | null;
  disease_code: string;
  disease_name: string;
  rule_type: string;
  rule_category?: RuleCategory;
  target_disease_code?: string;
  target_disease_name?: string;
  priority?: 'MUST_RULE_OUT' | 'COMMON' | '';
  diff_summary?: string;
  population_scope?: string;
  population_scope_label?: string;
  condition: {
    type: string;
    logic_mode?: 'k_of_n' | 'all_groups' | 'single' | 'differential';
    tier?: 'confirm' | 'early';
    boost_score?: number;
    target_disease_code?: string;
    target_disease_name?: string;
    priority?: string;
    leaves: GeneratedRuleLeaf[];
    min_hit: number;
  };
  min_hit: number;
  condition_text: string;
  source_edge_ids: string[];
  evidence_texts: string[];
  llm_reason?: string | null;
  test_case?: Record<string, unknown> | null;
  status: 'pending' | 'active' | 'rejected' | 'stale';
  human_locked?: number;
  /** 质量标记与自动确认的拦截原因（待审且未人工锁定时返回） */
  quality_flags?: string[];
  flag_labels?: string[];
  blocking_reasons?: string[];
  /** 审核血缘：auto = 同步时系统自动通过，human = 人工通过 */
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  reject_reason?: string | null;
  updated_at: string;
}

export interface DiseaseRuleCandidate {
  edge_id: string;
  standard_id?: string | null;
  standard_status: string;
  item_kind: 'lab' | 'exam' | 'symptom';
  item_code: string;
  item_name: string;
  population_scope?: string;
  population_scope_label?: string;
  judgment: StandardJudgment;
  judgment_text: string;
  evidence_text: string;
  source_name: string;
}

export interface RuleLeafSaveInput {
  source_phrase?: string;
  edge_id?: string;
  group_no?: number;
  leaf_role?: LeafRole;
  item_kind?: 'lab' | 'exam' | 'symptom';
  item_code?: string;
  item_name?: string;
  standard_id?: string | null;
  judgment?: StandardJudgment;
  evidence_text?: string;
  source_name?: string;
}

export interface RuleSavePayload {
  disease_code: string;
  disease_name?: string;
  rule_category?: RuleCategory;
  target_disease_code?: string;
  target_disease_name?: string;
  priority?: 'MUST_RULE_OUT' | 'COMMON';
  diff_summary?: string;
  leaves: RuleLeafSaveInput[];
  logic_mode?: 'k_of_n' | 'all_groups' | 'single' | 'differential';
  min_hit?: number;
  tier?: 'confirm' | 'early';
  boost_score?: number;
  llm_reason?: string;
  approve?: boolean;
}

export interface GeneratedRulePage {
  total: number;
  page: number;
  page_size: number;
  items: GeneratedRule[];
}

export async function generateRuleDrafts(opts?: string | { doc_id?: string; disease_code?: string; rule_category?: RuleCategory }) {
  const body = typeof opts === 'string' ? { doc_id: opts } : (opts || {});
  const { data } = await api.post('/knowledge/generated-rules/generate', body);
  return data as Record<string, number>;
}

export async function listDiseaseRuleCandidates(diseaseCode: string, ruleCategory: RuleCategory = 'suspected') {
  const { data } = await api.get('/knowledge/generated-rules/candidates', {
    params: { disease_code: diseaseCode, rule_category: ruleCategory },
  });
  return (data?.items || []) as DiseaseRuleCandidate[];
}

export async function listGeneratedRules(params: {
  doc_id?: string;
  status?: string;
  disease_code?: string;
  rule_category?: RuleCategory;
  page?: number;
  page_size?: number;
  exclude_rejected?: boolean;
}) {
  const { data } = await api.get('/knowledge/generated-rules', { params });
  return data as GeneratedRulePage;
}

export async function createGeneratedRule(payload: RuleSavePayload) {
  const { data } = await api.post('/knowledge/generated-rules', payload);
  return data as { ok: boolean; id: string; activated_standards?: number };
}

export async function updateGeneratedRule(ruleId: string, payload: RuleSavePayload) {
  const { data } = await api.put(`/knowledge/generated-rules/${ruleId}`, payload);
  return data as { ok: boolean; id: string; activated_standards?: number };
}

export async function approveGeneratedRule(ruleId: string, body?: { min_hit?: number; drop_leaf_index?: number }) {
  const { data } = await api.post(`/knowledge/generated-rules/${ruleId}/approve`, body || {});
  return data as { ok: boolean; activated_standards?: number };
}

export async function rejectGeneratedRule(ruleId: string, reason: string) {
  const { data } = await api.post(`/knowledge/generated-rules/${ruleId}/reject`, { reason });
  return data as { ok: boolean };
}

export interface RuleSimulateFinding {
  code: string;
  name?: string;
  leaf_index?: number;
  leaf_role?: LeafRole;
  available: boolean;
  dir: string;
  value: number | null;
  ref_upper: number | null;
  ref_lower: number | null;
  unit: string;
}

export interface RuleSimulateLeafResult {
  code: string;
  lab_name: string;
  group_no: number;
  leaf_role?: LeafRole;
  matched: boolean | null;
  detail: string;
}

export interface RuleSimulateResult {
  triggered: boolean;
  diff_status?: DiffStatus;
  supports?: string[];
  againsts?: string[];
  missing_tests?: string[];
  hit_leaves: number;
  group_hits: number;
  leaf_results: RuleSimulateLeafResult[];
  explanation: string;
}

export async function simulateGeneratedRule(ruleId: string, findings: RuleSimulateFinding[], populationScope = '') {
  const { data } = await api.post('/knowledge/generated-rules/simulate', {
    rule_id: ruleId,
    population_scope: populationScope,
    findings,
  });
  return data as RuleSimulateResult;
}

// ── 概念配置（判定口径，rule_concepts）────────────────────────────

export interface RuleConcept {
  code: string;
  label: string;
  kind: 'direction' | 'uln_multiplier';
  multiplier?: number | null;
  is_start: number;
  remark?: string | null;
  updated_at: string;
}

export async function listRuleConcepts(includeStopped = true) {
  const { data } = await api.get('/knowledge/generated-rules/concepts', { params: { include_stopped: includeStopped } });
  return data as { items: RuleConcept[] };
}

export async function saveRuleConcept(payload: { code: string; label: string; kind: string; multiplier?: number; remark?: string; is_start?: boolean }) {
  const { data } = await api.post('/knowledge/generated-rules/concepts', payload);
  return data as { ok: boolean };
}

export async function deleteRuleConcept(code: string) {
  const { data } = await api.delete(`/knowledge/generated-rules/concepts/${code}`);
  return data as { ok: boolean };
}

// ── 检验检查依据标准（basis_standards）────────────────────────────

export type JudgmentKind = 'review' | 'direction' | 'percentile' | 'uln_multiplier' | 'absolute';

export interface StandardJudgment {
  kind: JudgmentKind;
  derived_measure?: 'z_score' | 'ratio' | 'saturation';
  direction?: string;
  percentile?: number;
  multiplier?: number;
  operator?: string;
  value?: number;
  unit?: string;
}

export interface BasisStandard {
  id: string;
  edge_id: string;
  doc_id?: string | null;
  disease_code: string;
  disease_name: string;
  item_kind: 'lab' | 'exam';
  item_code: string;
  item_name: string;
  population_scope?: string;
  population_scope_label?: string;
  judgment: StandardJudgment;
  judgment_text: string;
  reference_range?: string;
  evidence_text?: string | null;
  source_name?: string | null;
  status: 'pending' | 'active' | 'rejected' | 'stale';
  human_locked?: number;
  quality_flags?: string[];
  flag_labels?: string[];
  blocking_reasons?: string[];
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  updated_at: string;
}

export async function generateBasisStandards(docId?: string) {
  const { data } = await api.post('/knowledge/basis-standards/generate', docId ? { doc_id: docId } : {});
  return data as Record<string, number>;
}

export async function listBasisStandards(params: { status?: string; disease_code?: string; page?: number; page_size?: number; exclude_rejected?: boolean }) {
  const { data } = await api.get('/knowledge/basis-standards', { params });
  return data as { total: number; items: BasisStandard[] };
}

export async function updateStandardJudgment(
  id: string,
  judgment: StandardJudgment,
  approveImmediately = false,
  referenceRange?: string,
) {
  const { data } = await api.put(`/knowledge/basis-standards/${id}/judgment`, {
    ...judgment,
    ...(referenceRange !== undefined ? { reference_range: referenceRange } : {}),
    approve_immediately: approveImmediately,
  });
  return data as { ok: boolean; affected_rules?: number };
}

export async function approveBasisStandard(id: string) {
  const { data } = await api.post(`/knowledge/basis-standards/${id}/approve`);
  return data as { ok: boolean };
}

export async function batchApproveBasisStandards(payload: {
  standard_ids?: string[];
  disease_code?: string;
}) {
  const { data } = await api.post('/knowledge/basis-standards/batch-approve', payload);
  return data as { ok: boolean; approved: number; blocked?: { id: string; reason: string }[] };
}

export async function rejectBasisStandard(id: string, reason: string) {
  const { data } = await api.post(`/knowledge/basis-standards/${id}/reject`, { reason });
  return data as { ok: boolean };
}

// ── 规则/标准同步业务库 ───────────────────────────────────────────

export interface RuleSyncResult {
  target: string;
  total: number;
  inserted?: number;
  updated?: number;
  leaves?: number;
  invalidated?: number;
  skipped_locked?: number;
  skipped_items?: { id?: string; item?: string; disease?: string; sync_source?: string; reason?: string }[];
  failed?: { id?: string; item?: string; disease?: string; reason?: string }[];
  status: string;
  batch_id?: string;
}

export async function syncRulesToBusiness(payload: {
  rule_ids?: string[];
  doc_id?: string;
  disease_code?: string;
  rule_category?: RuleCategory;
  dry_run?: boolean;
}) {
  const { data } = await api.post('/knowledge/sync-business/rules', payload);
  return data as RuleSyncResult;
}

export async function syncStandardsToBusiness(payload: {
  standard_ids?: string[];
  disease_code?: string;
  dry_run?: boolean;
}) {
  const { data } = await api.post('/knowledge/sync-business/standards', payload);
  return data as RuleSyncResult;
}

// ── AI 预审与批量审核 ──

export interface NodeReviewSource {
  field: string;
  quote: string;
  chunk_index: number;
  page_no?: number | null;
  section_title?: string | null;
  doc_id?: string;
}

export interface NodePropertySuggestion {
  key: string;
  label: string;
  action: 'keep' | 'update' | 'add' | 'clear';
  current_value: string;
  suggested_value: string;
  reason: string;
  evidence: string;
}

export interface NodeStandardizationHint {
  node_id: string;
  label: string;
  current_name: string;
  current_code: string;
  target_name: string;
  target_code: string;
  dict_code: string;
  merge_target_id: string;
  merge_target_name: string;
}

export interface NodeReviewReport {
  assessment: 'needs_revision' | 'insufficient_evidence' | 'no_obvious_issue';
  summary: string;
  findings: { area: string; problem: string; evidence: string; suggestion: string }[];
  missing_information: string[];
  property_suggestions?: NodePropertySuggestion[];
  field_labels?: Record<string, string>;
  standardization?: NodeStandardizationHint | null;
  sources: NodeReviewSource[];
  lookup?: {
    scope: 'disease' | 'node';
    terms: string[];
    candidates: (NodeReviewSource & {
      source_id: string;
      matched_term: string;
      supported_fields: string[];
      supporting_quote: string;
      note: string;
      status: 'supported' | 'insufficient' | 'unassessed';
    })[];
  };
}

export async function aiReviewNode(nodeId: string, signal?: AbortSignal): Promise<NodeReviewReport> {
  const { data } = await api.post(`/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/ai-review`, null, { signal });
  return data;
}

export interface RelationReviewItem {
  rel_id: string;
  start_node_name: string;
  end_node_name: string;
  relation_type: string;
  relation_name: string;
  direction: 'outbound' | 'inbound';
  current_status: string;
  quality_flags: string[];
  current_properties: Record<string, unknown>;
  action: 'keep' | 'update' | 'delete' | 'uncertain';
  suggested_properties: Record<string, unknown>;
  reason: string;
  evidence: string;
  doc_id: string;
  page_no?: number | null;
  chunk_index?: number | null;
  section_title?: string | null;
  endpoint_standardization?: NodeStandardizationHint | null;
}

export interface NodeRelationsReviewReport {
  node_id: string;
  node_name: string;
  total_in_scope: number;
  reviewed_count: number;
  offset: number;
  has_more: boolean;
  summary: string;
  items: RelationReviewItem[];
}

export async function aiReviewNodeRelations(
  nodeId: string,
  payload: {
    rel_ids?: string[];
    scope?: 'issues' | 'all' | 'selected';
    relation_type?: string;
    offset?: number;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<NodeRelationsReviewReport> {
  const { data } = await api.post(
    `/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/ai-review-relations`,
    payload,
    { signal },
  );
  return data;
}

export async function standardizeKgNodes(nodeIds?: string[]): Promise<{
  updated_nodes: number;
  merged_nodes: number;
  updated_relationships: number;
  standardized: { node_id: string; old_name: string; new_name: string; code: string }[];
  merged: { source_id: string; source_name: string; target_id: string; target_name: string; code: string; migrated_relationships: number }[];
}> {
  const { data } = await api.post('/knowledge/kg/standardize-nodes', nodeIds ? { node_ids: nodeIds } : {});
  return data;
}

export interface AiVerdictRow {
  id: string;
  doc_id?: string;
  label?: string;
  name?: string;
  relation_type?: string;
  start_node_name?: string;
  end_node_name?: string;
  properties_json?: string;
  status: string;
  dict_term_code?: string | null;
  quality_flags?: string | string[] | null;
  ai_verdict?: string | null;
  ai_reason?: string | null;
  ai_confidence?: number | null;
  ai_reviewed_at?: string | null;
}

export async function listKgPending(docId?: string): Promise<{
  nodes: AiVerdictRow[];
  relationships: AiVerdictRow[];
  /** 截断标记与总数（后端可选返回，旧版本可能缺失） */
  has_more?: boolean;
  total_nodes?: number;
  total_rels?: number;
}> {
  const { data } = await api.get('/knowledge/kg/pending', { params: docId ? { doc_id: docId } : {} });
  return data;
}

export async function aiReviewPending(
  docId: string,
  options?: { reviewAll?: boolean; onlyUnreviewed?: boolean; maxRounds?: number },
): Promise<{
  pending_nodes: number;
  pending_relationships: number;
  reviewed_nodes: number;
  reviewed_relationships: number;
  rounds?: number;
  remaining_nodes?: number;
  remaining_relationships?: number;
  failed_batches?: number;
}> {
  const { data } = await api.post('/knowledge/ai-review', {
    doc_id: docId,
    review_all: options?.reviewAll ?? false,
    only_unreviewed: options?.onlyUnreviewed ?? false,
    ...(options?.maxRounds ? { max_rounds: options.maxRounds } : {}),
  });
  return data;
}

export interface AiReviewStats {
  doc_id?: string | null;
  pending: {
    total: number;
    reviewed: number;
    unreviewed: number;
    stale?: number;
    verdicts: { approve: number; reject: number; uncertain: number };
  };
  calibration: {
    ai_adopted: number;
    human_agreed: number;
    human_overridden: number;
    human_total: number;
    agreement_rate: number | null;
  };
}

export async function getAiReviewStats(docId?: string): Promise<AiReviewStats> {
  const { data } = await api.get('/knowledge/ai-review/stats', { params: docId ? { doc_id: docId } : {} });
  return data;
}

export interface ExamBasisTerm {
  id: string;
  code: string;
  name: string;
  aliases: string[];
  updated_at?: string;
}

export async function listExamBasisTerms(): Promise<{ items: ExamBasisTerm[] }> {
  const { data } = await api.get('/knowledge/exam-basis/terms');
  return data;
}

export async function resolveExamBasisNode(
  nodeId: string,
  payload: {
    mode: 'new' | 'alias';
    canonical_name?: string;
    canonical_code?: string;
    aliases?: string[];
    target_term_id?: string;
    activate?: boolean;
  },
): Promise<{
  term: ExamBasisTerm & { created?: boolean };
  matched_nodes: number;
  activated_nodes: number;
  updated_relationships: number;
  activated_relationships: number;
}> {
  const { data } = await api.post(
    `/knowledge/kg/nodes/${encodeURIComponent(nodeId)}/resolve-exam-basis`,
    payload,
  );
  return data;
}

export async function kgReviewBatch(payload: {
  action: 'approve' | 'reject';
  doc_id?: string;
  node_ids?: string[];
  rel_ids?: string[];
  only_ai_verdict?: 'approve' | 'reject' | 'uncertain';
}): Promise<{ nodes: number; relationships: number }> {
  const { data } = await api.post('/knowledge/kg/review-batch', payload);
  return data;
}

// 撤销驳回：被驳回的节点 / 关系退回待审，节点按挂靠规则重算。
export async function kgReviewRestore(payload: {
  node_ids?: string[];
  rel_ids?: string[];
}): Promise<{ nodes: number; relationships: number; activated_nodes: number; unattached: string[] }> {
  const { data } = await api.post('/knowledge/kg/review-restore', payload);
  return data;
}

export interface AiRelationApplyItem {
  rel_id: string;
  action: 'keep' | 'update' | 'delete' | 'uncertain';
  properties?: Record<string, unknown>;
  reason?: string;
  end_node_name?: string;
}

// 采纳单节点关系 AI 审核的建议：记 AI 血缘；建议删除的改为驳回（可撤销），不物理删除。
export async function kgAiReviewApplyRelations(payload: {
  node_id: string;
  items: AiRelationApplyItem[];
}): Promise<{
  confirmed: number;
  rejected: number;
  failed: { rel_id: string; name: string; error: string }[];
  applied: { rel_id: string; action: string }[];
  detached_nodes: string[];
}> {
  const { data } = await api.post(
    `/knowledge/kg/nodes/${encodeURIComponent(payload.node_id)}/ai-review-apply-relations`,
    { items: payload.items },
  );
  return data;
}

// 回归：一键采纳 AI 建议后需要撤销手段——回滚 AI 血缘的 active 行。
export async function kgAiAdoptRollback(payload: {
  doc_id?: string;
  node_ids?: string[];
  rel_ids?: string[];
}): Promise<{ nodes: number; relationships: number; invalidation_failed?: boolean; invalidation_detail?: string }> {
  const { data } = await api.post('/knowledge/kg/ai-adopt-rollback', payload);
  return data;
}

export async function deleteTemplateGroup(groupId: string): Promise<{ deleted: string }> {
  const { data } = await api.delete(`/knowledge/template-groups/${groupId}`);
  return data;
}

// ── 字典绑定（类 → 字典）──────────────────────────────────────────────
// 表驱动配置：加一个类只加一行数据。没绑定的类 = 不挂码（设计如此）。

export interface DictSourceMeta {
  code: string;
  table: string;
  display_table: string;
  category: string;
  label: string;
  dict_name: string;
  dict_seq: string;
  type_filter?: string;
  source_kind: 'oracle_dict' | 'oracle_knowledge';
  editable: boolean;
}

export interface DictIdentity {
  dict_code: string;
  dict_table: string;
  dict_name: string;
  dict_seq: string;
  category?: string;
  source_kind?: string;
  type_filter?: string;
}

export interface DictBindingRow {
  class_code: string;
  class_name: string;
  category: string;
  category_label?: string;
  dict_code: string;
  dict_table: string;
  dict_name: string;
  dict_seq: string;
  source: 'builtin' | 'user';
  source_kind?: 'oracle_dict' | 'oracle_knowledge' | 'local_dict' | 'unconfigured';
  sync_mode?: 'strict' | 'best_effort' | 'local_alias' | 'none';
  enabled: boolean;
  /** dict_code 非空且启用 = 该类词条参与 AC 匹配 */
  matchable: boolean;
  terms: number;
  /** 图谱元模型里有没有这个类（false = 历史别名） */
  in_graph: boolean;
}

export interface DictBindingCategory {
  category: string;
  label?: string;
  dict_code: string;
  dict_name: string;
  dict_table: string;
  dict_seq: string;
  source_kind?: 'oracle_dict' | 'oracle_knowledge' | 'local_dict' | 'unconfigured';
  oracle_source_code?: string;
  display_table?: string;
  editable?: boolean;
  terms: number;
  last_import?: string;
  classes: string[];
  enabled_classes?: string[];
  disabled_classes?: string[];
  matchable: boolean;
  local_matchable?: boolean;
  sync_modes?: string[];
}

export interface DictBindingsPayload {
  bindings: DictBindingRow[];
  categories: DictBindingCategory[];
  unbound: { class_code: string; class_name: string }[];
  options: {
    categories: string[];
    category_labels?: Record<string, string>;
    identities: DictIdentity[];
    sources?: DictSourceMeta[];
  };
  stats: {
    graph_classes: number;
    bound_classes: number;
    enabled_bound_classes?: number;
    alias_rows: number;
    matchable_classes: number;
    local_dict_classes?: number;
    unbound_classes: number;
    terms: number;
  };
}

export async function listDictBindings(): Promise<DictBindingsPayload> {
  const { data } = await api.get('/knowledge/dict-bindings');
  return data;
}

export async function saveDictBinding(
  classCode: string,
  payload: { category: string } & Partial<DictIdentity> & { enabled?: boolean; propagate_category?: boolean },
): Promise<DictBindingRow & { affected_siblings: number }> {
  const { data } = await api.put(`/knowledge/dict-bindings/${encodeURIComponent(classCode)}`, payload);
  return data;
}

export async function updateDictCategory(
  category: string,
  payload: Partial<DictIdentity>,
): Promise<{
  category: string;
  dict_code: string;
  dict_table: string;
  dict_name: string;
  dict_seq: string;
  affected_classes: string[];
  affected: number;
}> {
  const { data } = await api.put(`/knowledge/dict-bindings/categories/${encodeURIComponent(category)}`, payload);
  return data;
}

export async function deleteDictBinding(classCode: string): Promise<{ deleted: string }> {
  const { data } = await api.delete(`/knowledge/dict-bindings/${encodeURIComponent(classCode)}`);
  return data;
}

// ── 专病发布批次（预检 → Oracle 写入 → CDSS 消费验证 → 安全撤回）──────

export interface PublishPrecheckIssue {
  code: string;
  entity_type?: string;
  local_id?: string;
  name?: string;
  message: string;
  detail?: Record<string, unknown>;
}

export interface PublishPrecheckResult {
  passed: boolean;
  disease_codes: string[];
  doc_id?: string | null;
  stages: {
    review: string;
    precheck: string;
    oracle_sync: string;
    cdss_verify: string;
  };
  counts: {
    active_diseases: number;
    active_nodes: number;
    active_relationships: number;
    active_standards: number;
    active_rules: number;
    pending_nodes: number;
    pending_relationships: number;
    pending_standards: number;
    pending_rules: number;
  };
  matchable_coding: {
    total: number;
    coded: number;
    uncoded: number;
    coded_rate: number | null;
    uncoded_samples: { id: string; label: string; name: string }[];
  };
  blockers: PublishPrecheckIssue[];
  warnings: PublishPrecheckIssue[];
  dry_run: Record<string, unknown>;
}

export interface PublishBatchSummary {
  id: string;
  name: string;
  disease_codes: string[];
  doc_id?: string | null;
  pack_id?: string | null;
  status: 'prechecked' | 'publishing' | 'synced_pending_verify' | 'verified' | 'partial_failed' | 'rolled_back';
  stages: Record<string, string>;
  item_counts?: Record<string, number>;
  verify_result?: Record<string, unknown>;
  operator: string;
  created_at: string;
  updated_at: string;
  items?: {
    entity_type: string;
    local_id: string;
    disease_code: string;
    label_or_kind: string;
    name: string;
    std_code: string;
    status: string;
    business_id: string;
    error_message: string;
  }[];
}

export async function publishPrecheck(payload: {
  disease_codes: string[];
  doc_id?: string;
  include_dry_run?: boolean;
}): Promise<PublishPrecheckResult> {
  const { data } = await api.post('/knowledge/publish/precheck', payload);
  return data;
}

export async function createPublishBatch(payload: {
  disease_codes: string[];
  name?: string;
  doc_id?: string;
  dry_run?: boolean;
}): Promise<PublishBatchSummary> {
  const { data } = await api.post('/knowledge/publish/batches', payload);
  return data;
}

export async function listPublishBatches(limit = 30): Promise<{ items: PublishBatchSummary[] }> {
  const { data } = await api.get('/knowledge/publish/batches', { params: { limit } });
  return data;
}

export async function getPublishBatch(batchId: string): Promise<PublishBatchSummary> {
  const { data } = await api.get(`/knowledge/publish/batches/${encodeURIComponent(batchId)}`);
  return data;
}

export async function retryPublishBatch(batchId: string): Promise<PublishBatchSummary> {
  const { data } = await api.post(`/knowledge/publish/batches/${encodeURIComponent(batchId)}/retry`);
  return data;
}

export async function verifyPublishBatch(
  batchId: string,
  payload?: { verify_url?: string; sample_patient?: Record<string, unknown> },
): Promise<{ verified: boolean; status: string; message: string; batch?: PublishBatchSummary }> {
  const { data } = await api.post(`/knowledge/publish/batches/${encodeURIComponent(batchId)}/verify`, payload || {});
  return data;
}

export async function rollbackPublishBatch(
  batchId: string,
  force = false,
): Promise<{
  batch_id: string;
  invalidated: number;
  invalidation_failed?: boolean;
  invalidation_detail?: string;
  skipped_shared_nodes: { local_id: string; label: string; name: string; reason: string }[];
}> {
  const { data } = await api.post(`/knowledge/publish/batches/${encodeURIComponent(batchId)}/rollback`, { force });
  return data;
}
