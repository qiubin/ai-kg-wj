import { api } from './client';

export interface KnowledgeTemplate {
  id: string;
  name: string;
  template_type: 'knowledge' | 'graph';
  payload: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface GeneratedData {
  knowledge_items: any[];
  knowledge_sections: any[];
  kg_nodes: any[];
  kg_relationships: any[];
  kg_pending_nodes?: any[];
  kg_pending_relationships?: any[];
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

export async function syncGraphMetaModel() {
  const { data } = await api.post('/knowledge/sync_meta_model');
  return data;
}

export async function extractKnowledge(payload: {
  doc_id?: string;
  doc_ids?: string[];
  knowledge_template_id?: string;
  graph_template_id?: string;
  knowledge_type?: string;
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

export async function getExtractJob(jobId: string) {
  const { data } = await api.get('/knowledge/extract/jobs/' + jobId);
  return data as ExtractJob;
}

export async function retryExtractJob(jobId: string) {
  const { data } = await api.post('/knowledge/extract/jobs/' + jobId + '/retry');
  return data;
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

export async function approveGraph(docId: string, nodeIds?: string[]) {
  const { data } = await api.post('/knowledge/graph/approve', { doc_id: docId, node_ids: nodeIds });
  return data;
}
export async function rejectGraph(docId: string, nodeIds?: string[]) {
  const { data } = await api.post('/knowledge/graph/reject', { doc_id: docId, node_ids: nodeIds });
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
