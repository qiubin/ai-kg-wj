import { api } from './client';

export interface StatsData {
  documents: { total: number; indexed: number };
  chunks: { total: number };
  knowledge: { total: number };
  graph: {
    nodes_active: number;
    nodes_pending: number;
    relationships_active: number;
    relationships_pending: number;
  };
  templates: { total: number };
  crawler: { tasks: number; results: number };
  node_label_distribution: { label: string; cnt: number }[];
  recent_documents: { id: string; filename: string; title: string; status: string; created_at: string }[];
  recent_jobs: { id: string; doc_id: string; status: string; message: string; created_at: string }[];
}

export async function getStats() {
  const { data } = await api.get('/stats');
  return data as StatsData;
}
