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

export async function listDocuments(): Promise<DocumentItem[]> {
  const { data } = await api.get('/documents');
  return data;
}

export async function parseDocument(docId: string) {
  const { data } = await api.post(`/documents/${docId}/parse`);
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

export async function getAllChunks(page: number = 1, pageSize: number = 20, keyword: string = ''): Promise<{total: number, items: ChunkItem[]}> {
  const params: Record<string, any> = { page, page_size: pageSize };
  if (keyword) {
    params.keyword = keyword;
  }
  const { data } = await api.get('/documents/chunks', { params });
  return data;
}

export interface ChunkSearchItem {
  chunk_id: string;
  doc_id: string;
  doc_title: string;
  section_title: string;
  page_no: number;
  chunk_index: number;
  content: string;
  score: number;
  preview: string;
}

export async function searchChunks(q: string, page: number = 1, pageSize: number = 20, docId?: string): Promise<{total: number, items: ChunkSearchItem[]}> {
  const params: Record<string, any> = { q, page, page_size: pageSize };
  if (docId) {
    params.doc_id = docId;
  }
  const { data } = await api.get('/documents/search', { params });
  return data;
}
