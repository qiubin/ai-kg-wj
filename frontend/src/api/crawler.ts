import { api } from './client';

export interface CrawlerTask {
  id: string;
  name: string;
  urls: string[];
  status: string;
  total_urls: number;
  crawled_count: number;
  failed_count: number;
  message?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CrawlerResult {
  id: string;
  task_id: string;
  url: string;
  title: string;
  content_preview: string;
  doc_id?: string | null;
  status: string;
  error?: string | null;
  created_at: string;
}

export async function createCrawlerTask(name: string, urls: string[]): Promise<CrawlerTask> {
  const { data } = await api.post('/crawler/tasks', { name, urls });
  return data;
}

export async function listCrawlerTasks(): Promise<CrawlerTask[]> {
  const { data } = await api.get('/crawler/tasks');
  return data;
}

export async function getCrawlerTask(taskId: string): Promise<CrawlerTask> {
  const { data } = await api.get(`/crawler/tasks/${taskId}`);
  return data;
}

export async function runCrawlerTask(taskId: string): Promise<CrawlerTask> {
  const { data } = await api.post(`/crawler/tasks/${taskId}/run`);
  return data;
}

export async function getCrawlerResults(taskId: string): Promise<CrawlerResult[]> {
  const { data } = await api.get(`/crawler/tasks/${taskId}/results`);
  return data;
}

export async function importCrawlerResults(taskId: string, resultIds: string[]) {
  const { data } = await api.post(`/crawler/tasks/${taskId}/import`, { result_ids: resultIds });
  return data as { imported: number; errors: string[] };
}
