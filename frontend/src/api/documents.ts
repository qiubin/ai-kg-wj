import { api } from './client';
import type { ChunkItem, DocumentItem } from '../types';

export async function uploadDocument(file: File): Promise<DocumentItem> {
  const form = new FormData();
  form.append('file', file);
  const { data } = await api.post('/documents/upload', form, {
    headers: { 'Content-Type': 'multipart/form-data' }
  });
  return data;
}

export async function uploadDocuments(files: File[], onProgress: (completed: number) => void) {
  const failures: { name: string; reason: string }[] = [];
  for (const [index, file] of files.entries()) {
    try {
      await uploadDocument(file);
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
      failures.push({
        name: file.name,
        reason: typeof detail === 'string' && detail.trim() ? detail : '上传失败，请重试',
      });
    }
    onProgress(index + 1);
  }
  return { uploaded: files.length - failures.length, failures };
}

export async function listDocuments(): Promise<DocumentItem[]> {
  const { data } = await api.get('/documents');
  return data;
}

export async function getDocument(docId: string): Promise<DocumentItem> {
  const { data } = await api.get(`/documents/${docId}`);
  return data;
}

export function documentSourceUrl(docId: string, page?: number | null) {
  return `${api.defaults.baseURL}/documents/${encodeURIComponent(docId)}/source${page ? `#page=${page}` : ''}`;
}

export type ParseMode = 'auto' | 'docling' | 'force_ocr';

export interface ParseOptions {
  force?: boolean;
  mode?: ParseMode;
}

export async function parseDocument(docId: string, options?: ParseOptions) {
  const params: Record<string, string | boolean> = {};
  if (options?.force) params.force = true;
  if (options?.mode && options.mode !== 'auto') params.mode = options.mode;
  const { data } = await api.post(`/documents/${docId}/parse`, null, { params });
  return data;
}

export async function deleteDocument(docId: string) {
  const { data } = await api.delete(`/documents/${docId}`);
  return data;
}

export async function getChunks(docId: string): Promise<ChunkItem[]> {
  const { data } = await api.get(`/documents/${docId}/chunks`);
  return data;
}
