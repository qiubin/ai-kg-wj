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
}

export async function saveKnowledgeTemplate(name: string, templateType: 'knowledge' | 'graph', payload: Record<string, unknown>) {
  const { data } = await api.post('/knowledge/templates', { name, template_type: templateType, payload });
  return data as KnowledgeTemplate;
}

export async function updateKnowledgeTemplate(id: string, name: string, templateType: 'knowledge' | 'graph', payload: Record<string, unknown>) {
  const { data } = await api.put(`/knowledge/templates/${id}`, { name, template_type: templateType, payload });
  return data as KnowledgeTemplate;
}

export async function deleteKnowledgeTemplate(id: string) {
  const { data } = await api.delete(`/knowledge/templates/${id}`);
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
  const { data } = await api.get(`/knowledge/extract/jobs/${jobId}`);
  return data as ExtractJob;
}

export async function retryExtractJob(jobId: string) {
  const { data } = await api.post(`/knowledge/extract/jobs/${jobId}/retry`);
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

export async function deleteKnowledgeItem(itemId: string) {
  const { data } = await api.delete(`/knowledge/items/${itemId}`);
  return data;
}

export async function deleteKgNode(nodeId: string) {
  const { data } = await api.delete(`/knowledge/kg/nodes/${nodeId}`);
  return data;
}

export async function deleteKgRelationship(relId: string) {
  const { data } = await api.delete(`/knowledge/kg/relationships/${relId}`);
  return data;
}
