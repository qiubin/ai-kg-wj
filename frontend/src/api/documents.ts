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
