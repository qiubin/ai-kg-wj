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
    page_count?: number;
    source_page_count?: number;
    processed_page_count?: number;
    coverage_ratio?: number;
    effective_coverage_ratio?: number;
    dropped_pages?: number[];
    failed_pages?: number[];
    image_heavy_pages?: number[];
    block_count?: number;
    text_block_count?: number;
    table_count?: number;
    flat_table_count?: number;
    duplicate_block_ratio?: number;
    char_count?: number;
    has_text?: boolean;
    has_tables?: boolean;
    garbled_ratio?: number;
    pua_char_count?: number;
    empty_page_ratio?: number;
    page_numbers_known?: boolean;
    embedded_image_count?: number;
    nested_table_count?: number;
    table_recovery_candidate_count?: number;
    score?: number;
    extraction_blocked?: boolean;
    extraction_scope?: {
      mode: "partial" | "blocked";
      eligible_chunks: number;
      excluded_chunks: number;
      eligible_chars?: number;
      total_chars?: number;
      eligible_char_ratio?: number;
      affected_pages: number[];
    };
    blocking_reasons?: string[];
    score_kind?: string;
    needs_review?: boolean;
    review_block_count?: number;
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
