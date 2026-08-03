export interface DocumentItem {
  id: string;
  filename: string;
  title: string;
  mime_type?: string | null;
  status: string;
  file_path: string;
  parsed_path?: string | null;
  error?: string | null;
  created_at: string;
  updated_at: string;
  chunk_count: number;
}

export interface ChunkItem {
  id: string;
  doc_id: string;
  doc_title: string;
  content: string;
  page_no?: number | null;
  section_title?: string | null;
  chunk_index: number;
  metadata: Record<string, unknown>;
  created_at: string;
}
