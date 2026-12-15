import type { ChunkItem, DocumentItem } from '../types';

export function parseStatus(status: string) {
  if (status === 'failed') return { text: '解析失败', color: 'red' };
  if (status === 'parsing') return { text: '解析中', color: 'processing' };
  if (['parsed', 'indexing', 'indexed'].includes(status)) return { text: '解析完成', color: 'green' };
  return { text: '待解析', color: 'blue' };
}

export function extractionSummary(doc: DocumentItem) {
  const quality = doc.parse_quality;
  const scope = quality?.extraction_scope;
  if (!['parsed', 'indexing', 'indexed'].includes(doc.status)) {
    return { text: '尚未完成解析，抽取范围待评估', blocked: true, partial: false };
  }
  if (quality?.extraction_blocked || scope?.mode === 'blocked' || doc.dropped_pages?.length) {
    return { text: '当前解析结果暂不可用于抽取，请查看原因并重新解析', blocked: true, partial: false };
  }
  if (!doc.chunk_count) {
    return { text: '暂无可用于抽取的切片，请检查原文并重新解析', blocked: true, partial: false };
  }
  if (scope?.mode === 'partial') {
    return {
      text: `本次可使用 ${scope.eligible_chunks}/${doc.chunk_count} 个切片，${scope.excluded_chunks} 个切片未参与抽取`,
      blocked: false, partial: true,
    };
  }
  return { text: `本次可使用全部 ${doc.chunk_count} 个切片`, blocked: false, partial: false };
}

const REVIEW_REASON_LABELS: Record<string, string> = {
  unresolved_table: '表格行列未验证，整表及表注已隔离',
  unresolved_figure: '图示或图注对应关系未验证，已隔离待复核',
  numeric_uncertain: '数字标点、比例或单位存在疑点，需核对原页',
  suspected_diagram: '疑似流程图，箭头及分支关系未恢复',
  flat_table: '表格已压平，行列对应尚未恢复',
  ragged_table: '表格各行列数不一致',
  image_table: '表格包含图片，图像文字需对照原页复核',
  missing_table_numbers: '表格数值与原文文字层存在差异',
  missing_table_text: '表格文字与区域原文存在差异',
  missing_table_measurements: '表格数值/单位/比较符号与原文不一致',
  cell_position_conflict: '表格数值与原页对应行列不一致',
  ambiguous_cell_layout: '单元格存在叠字或基线歧义',
  sparse_table: '表格空格较多，可能是合并单元格或识别不完整',
};

const TABLE_OR_FIGURE_REF_RE = /(?:图|表)\s*(?:[0-9０-９一二三四五六七八九十]+|中|所示)|(?:见|参照|上述|下列)[图表]|\b(?:table|fig(?:ure)?\.?)\s*\d/i;

export function isChunkExcluded(chunk: ChunkItem): boolean {
  return chunk.metadata?.extraction_eligible === false;
}

export function isTableChunk(chunk: ChunkItem): boolean {
  return chunk.metadata?.content_type === 'table' || chunk.content.startsWith('[TABLE]');
}

export function getChunkPageLabel(chunk: ChunkItem): string | null {
  const range = chunk.metadata?.page_range;
  if (Array.isArray(range) && range.length >= 2 && Number(range[0]) && Number(range[1]) && Number(range[0]) !== Number(range[1])) {
    return `第 ${range[0]}-${range[1]} 页`;
  }
  if (chunk.page_no) return `第 ${chunk.page_no} 页`;
  return null;
}

export function getChunkExclusionReason(chunk: ChunkItem): string {
  const meta = chunk.metadata || {};
  if (typeof meta.exclusion_reason === 'string' && meta.exclusion_reason.trim()) {
    return meta.exclusion_reason.trim();
  }
  if (Array.isArray(meta.review_reasons) && meta.review_reasons.length > 0) {
    const labels = meta.review_reasons
      .map(code => REVIEW_REASON_LABELS[String(code)] || String(code))
      .filter(Boolean);
    if (labels.length > 0) return labels.join('；');
  }
  if (meta.suspected_diagram) return REVIEW_REASON_LABELS.suspected_diagram;
  if (isTableChunk(chunk)) return '表格尚未通过原文网格坐标校验，已隔离保护';
  if (meta.heading_only) return '仅包含章节标题，无正文内容';
  if (TABLE_OR_FIGURE_REF_RE.test(chunk.section_title || '') || TABLE_OR_FIGURE_REF_RE.test(chunk.content || '')) {
    return '包含图表引用（如「表/图」），为防混入图表文字已隔离';
  }
  if (Array.isArray(meta.page_range) && meta.page_range.length >= 2 && Number(meta.page_range[0]) !== Number(meta.page_range[1])) {
    return '跨页段落未能与原页文字层逐字精确对齐，已隔离保护';
  }
  return '未通过原文文字层精确对齐校验，已隔离保护';
}

export function formatCharCount(count: number): string {
  if (count >= 10000) return `${(count / 10000).toFixed(2)} 万字`;
  return `${count.toLocaleString()} 字`;
}

export function formatPercent(ratio: number | undefined | null): string {
  if (typeof ratio !== 'number' || Number.isNaN(ratio)) return '-';
  const pct = ratio * 100;
  if (pct === 0) return '0%';
  if (pct === 100) return '100%';
  return `${pct.toFixed(1)}%`;
}

export function summarizeQuality(doc: DocumentItem, chunks: ChunkItem[]) {
  const q = doc.parse_quality;
  const scope = q?.extraction_scope;
  const totalChunks = doc.chunk_count || chunks.length;
  const excludedChunks = chunks.filter(isChunkExcluded);
  const excludedCount = scope?.excluded_chunks ?? excludedChunks.length;
  const eligibleCount = scope?.eligible_chunks ?? Math.max(0, totalChunks - excludedCount);
  const eligiblePercent = totalChunks > 0 ? Math.round((eligibleCount / totalChunks) * 1000) / 10 : 0;

  const sourcePages = doc.source_page_count ?? q?.source_page_count ?? q?.page_count ?? null;
  const processedPages = q?.processed_page_count ?? q?.page_count ?? sourcePages;
  const coverageRatio = typeof q?.coverage_ratio === 'number'
    ? q.coverage_ratio
    : (sourcePages && processedPages ? processedPages / sourcePages : null);

  const affectedPages = Array.from(new Set([
    ...(scope?.affected_pages || []),
    ...excludedChunks.map(c => c.page_no).filter((p): p is number => typeof p === 'number' && p > 0),
  ])).sort((a, b) => a - b);

  const tableCount = q?.table_count ?? chunks.filter(isTableChunk).length;
  const textBlockCount = q?.text_block_count ?? null;
  const flatTableCount = q?.flat_table_count ?? 0;
  const charCount = q?.char_count ?? chunks.reduce((sum, c) => sum + (c.content?.length || 0), 0);
  const garbledRatio = typeof q?.garbled_ratio === 'number' ? q.garbled_ratio : null;
  const emptyPageRatio = typeof q?.empty_page_ratio === 'number' ? q.empty_page_ratio : null;
  const imageHeavyPages = q?.image_heavy_pages || [];
  const droppedPages = Array.from(new Set([
    ...(doc.dropped_pages || []),
    ...(q?.dropped_pages || []),
    ...(q?.failed_pages || []),
  ])).sort((a, b) => a - b);

  return {
    totalChunks,
    eligibleCount,
    excludedCount,
    eligiblePercent,
    excludedChunks,
    affectedPages,
    sourcePages,
    processedPages,
    coverageRatio,
    tableCount,
    textBlockCount,
    flatTableCount,
    charCount,
    garbledRatio,
    emptyPageRatio,
    imageHeavyPages,
    droppedPages,
  };
}
