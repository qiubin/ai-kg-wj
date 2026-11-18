import { api } from './client';

export interface KnowledgeTemplate {
  id: string;
  name: string;
  template_type: 'knowledge' | 'graph';
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface GraphTemplateGroup { id: string; name: string }

export async function listTemplateGroups(): Promise<GraphTemplateGroup[]> {
  const { data } = await api.get('/knowledge/template-groups');
  return data;
}

export async function createTemplateGroup(name: string): Promise<GraphTemplateGroup> {
  const { data } = await api.post('/knowledge/template-groups', { name });
  return data;
}

export async function renameTemplateGroup(id: string, name: string): Promise<GraphTemplateGroup> {
  const { data } = await api.put(`/knowledge/template-groups/${id}`, { name });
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
  graph_template_id: string;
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
  knowledge_type?: string;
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

export async function getGeneratedKnowledge(pageSize = 2000) {
  const { data } = await api.get('/knowledge/generated', { params: { page_size: pageSize } });
  return data as GeneratedData;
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

export async function updateKgNode(nodeId: string, payload: { name?: string; label?: string; code?: string; properties?: Record<string, any>; status?: string }) {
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

export async function updateKgRelationship(relId: string, payload: { relation_name?: string; relation_type?: string; properties?: Record<string, any>; status?: string }) {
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

/** 需求3：图谱数据同步 -- 图谱节点实例 -> zycdss.neo4j_node / neo4j_relationship */
export async function syncGraphToBusiness(payload: {
  node_ids?: string[];
  doc_id?: string;
  dry_run?: boolean;
}) {
  const { data } = await api.post('/knowledge/sync-business/graph', payload);
  return data as GraphSyncResult;
}

// ── 组合规则（generated_rules）─────────────────────────────────

export interface GeneratedRuleLeaf {
  item_kind?: 'lab' | 'exam' | 'symptom';
  lab_code: string;
  lab_name: string;
  edge_id?: string;
  standard_id?: string | null;
  standard_status?: 'pending' | 'active' | 'rejected' | 'stale';
  group_no?: number;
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
  condition: {
    type: string;
    logic_mode?: 'k_of_n' | 'all_groups';
    tier?: 'confirm' | 'early';
    boost_score?: number;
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
  judgment: StandardJudgment;
  judgment_text: string;
  evidence_text: string;
  source_name: string;
}

export interface RuleSavePayload {
  disease_code: string;
  disease_name?: string;
  leaves: { edge_id: string; group_no?: number }[];
  logic_mode?: 'k_of_n' | 'all_groups';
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

export async function generateRuleDrafts(opts?: string | { doc_id?: string; disease_code?: string }) {
  const body = typeof opts === 'string' ? { doc_id: opts } : (opts || {});
  const { data } = await api.post('/knowledge/generated-rules/generate', body);
  return data as Record<string, number>;
}

export async function listDiseaseRuleCandidates(diseaseCode: string) {
  const { data } = await api.get('/knowledge/generated-rules/candidates', {
    params: { disease_code: diseaseCode },
  });
  return (data?.items || []) as DiseaseRuleCandidate[];
}

export async function listGeneratedRules(params: {
  doc_id?: string;
  status?: string;
  disease_code?: string;
  page?: number;
  page_size?: number;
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

export type JudgmentKind = 'direction' | 'percentile' | 'uln_multiplier' | 'absolute';

export interface StandardJudgment {
  kind: JudgmentKind;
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
  judgment: StandardJudgment;
  judgment_text: string;
  reference_range?: string;
  evidence_text?: string | null;
  source_name?: string | null;
  status: 'pending' | 'active' | 'rejected' | 'stale';
  human_locked?: number;
  updated_at: string;
}

export async function generateBasisStandards(docId?: string) {
  const { data } = await api.post('/knowledge/basis-standards/generate', docId ? { doc_id: docId } : {});
  return data as Record<string, number>;
}

export async function listBasisStandards(params: { status?: string; disease_code?: string; page?: number; page_size?: number }) {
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
  return data as { ok: boolean; approved: number };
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
  failed?: { id?: string; item?: string; disease?: string; reason?: string }[];
  status: string;
  batch_id?: string;
}

export async function syncRulesToBusiness(payload: {
  rule_ids?: string[];
  doc_id?: string;
  disease_code?: string;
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
