import { api } from './client';

export interface TableInfo {
  name: string;
  schema: string;
}

export interface QueryResult {
  columns?: string[];
  data?: Record<string, any>[];
  message?: string;
  rows_affected?: number;
}

export async function getTables(): Promise<{ tables: TableInfo[] }> {
  const { data } = await api.get('/db_explorer/tables');
  return data;
}

export async function executeQuery(query: string): Promise<QueryResult> {
  const { data } = await api.post('/db_explorer/query', { query });
  return data;
}
