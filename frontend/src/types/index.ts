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
  /** 解析降级通过时被丢弃的页码（后端 get_document 透出，≤20% 缺页仍可解析） */
  dropped_pages?: number[];
  source_page_count?: number | null;
  parse_quality?: {
    extraction_blocked?: boolean;
    extraction_scope?: { mode: "partial" | "blocked"; eligible_chunks: number; excluded_chunks: number; affected_pages: number[] };
    blocking_reasons?: string[];
    score_kind?: string;
    needs_review?: boolean;
    issues?: { code: string; message: string; page_no?: number | null; block_id?: string }[];
  } | null;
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
