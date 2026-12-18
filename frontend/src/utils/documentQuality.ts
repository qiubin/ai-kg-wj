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
  unrecognized_scan_pages: '扫描页未能识别出有效正文',
  nested_table_unrecovered: '嵌套表格行列未能可靠还原',
  unresolved_table: '表格行列未验证，整表及表注已隔离',
  unresolved_figure: '图示或图注对应关系未验证，已隔离待复核',
  numeric_uncertain: '数字标点、比例或单位存在疑点，需核对原页',
  prose_conflict: '原解析和文字层的数值、单位或限定条件不一致',
  image_ocr_uncertain: '图片文字或阅读顺序未能可靠确认',
  image_overlay_text: '图片与文字层重叠，相关内容已隔离',
  native_prose_unmatched: '原解析正文与文字层重建结果存在差异',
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
  docx_embedded_images: 'Word 文档包含内嵌图片，图片内文字未参与解析',
  docx_nested_tables: 'Word 文档包含嵌套表格，内层表格行列已展平入外层单元格',
};

const TABLE_ISSUE_CODES = new Set([
  'flat_table',
  'ragged_table',
  'image_table',
  'missing_table_numbers',
  'missing_table_text',
  'missing_table_measurements',
  'cell_position_conflict',
  'ambiguous_cell_layout',
  'unresolved_table',
  'nested_table_unrecovered',
]);

export function extractionBadge(doc: DocumentItem): {
  text: string;
  color: string;
  tooltip: string;
} | null {
  if (!['parsed', 'indexing', 'indexed'].includes(doc.status)) {
    return null;
  }
  const summary = extractionSummary(doc);
  const scope = doc.parse_quality?.extraction_scope;
  if (summary.blocked) {
    return {
      text: '暂不可抽',
      color: 'red',
      tooltip: summary.text,
    };
  }
  if (summary.partial && scope) {
    return {
      text: `部分可抽 ${scope.eligible_chunks}/${doc.chunk_count}`,
      color: 'orange',
      tooltip: summary.text,
    };
  }
  if (doc.parse_quality?.needs_review) {
    return {
      text: '可抽 · 待复核',
      color: 'gold',
      tooltip: '全部切片均可抽取，但存在待复核提示，点击查看详情',
    };
  }
  return {
    text: '全部可抽',
    color: 'green',
    tooltip: summary.text,
  };
}

export function dedupeBlockingReasons(doc: DocumentItem | null | undefined): string[] {
  if (!doc) return [];
  const blocking = doc.parse_quality?.blocking_reasons || [];
  const hasMissingPageReason = blocking.some(r => r.includes('缺失') || r.includes('失败页'));
  const extra = !hasMissingPageReason && doc.dropped_pages?.length
    ? [`缺失第 ${doc.dropped_pages.join('、')} 页`]
    : [];
  return [...new Set([...blocking, ...extra])];
}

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
  const summary = extractionSummary(doc);
  const totalChunks = doc.chunk_count || chunks.length;
  const excludedChunks = chunks.filter(isChunkExcluded);
  const isBlocked = summary.blocked;
  const excludedCount = isBlocked
    ? totalChunks
    : (scope?.excluded_chunks ?? excludedChunks.length);
  const eligibleCount = isBlocked
    ? 0
    : (scope?.eligible_chunks ?? Math.max(0, totalChunks - excludedCount));
  const eligiblePercent = totalChunks > 0 ? Math.round((eligibleCount / totalChunks) * 1000) / 10 : 0;

  let eligibleCharRatio: number | null = null;
  if (isBlocked) {
    eligibleCharRatio = 0;
  } else if (typeof scope?.eligible_char_ratio === 'number') {
    eligibleCharRatio = scope.eligible_char_ratio;
  } else if (chunks.length > 0) {
    const totalChunkChars = chunks.reduce((sum, c) => sum + (c.content?.length || 0), 0);
    if (totalChunkChars > 0) {
      const eligibleChunkChars = chunks
        .filter(c => !isChunkExcluded(c))
        .reduce((sum, c) => sum + (c.content?.length || 0), 0);
      eligibleCharRatio = Math.round((eligibleChunkChars / totalChunkChars) * 10000) / 10000;
    }
  }

  const isPaginated = q?.page_numbers_known !== false
    && (!doc.filename || doc.filename.toLowerCase().endsWith('.pdf'));

  const sourcePages = isPaginated
    ? (doc.source_page_count ?? q?.source_page_count ?? q?.page_count ?? null)
    : null;
  const processedPages = isPaginated
    ? (q?.processed_page_count ?? q?.page_count ?? sourcePages)
    : null;
  const coverageRatio = !isPaginated
    ? null
    : (typeof q?.coverage_ratio === 'number'
      ? q.coverage_ratio
      : (sourcePages && processedPages ? processedPages / sourcePages : null));

  const affectedPages = Array.from(new Set([
    ...(scope?.affected_pages || []),
    ...excludedChunks.map(c => c.page_no).filter((p): p is number => typeof p === 'number' && p > 0),
  ])).sort((a, b) => a - b);

  const tableCount = q?.table_count ?? chunks.filter(isTableChunk).length;
  const textBlockCount = q?.text_block_count ?? null;
  const flatTableCount = q?.flat_table_count ?? 0;
  const issues = q?.issues || [];
  const tableIssueCount = issues.filter(i => TABLE_ISSUE_CODES.has(i.code)).length;
  const embeddedImageCount = q?.embedded_image_count ?? 0;
  const nestedTableCount = q?.nested_table_count ?? 0;
  const puaCharCount = q?.pua_char_count ?? 0;
  const tableRecoveryCandidateCount = q?.table_recovery_candidate_count ?? 0;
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
    eligibleCharRatio,
    excludedChunks,
    affectedPages,
    isPaginated,
    sourcePages,
    processedPages,
    coverageRatio,
    tableCount,
    textBlockCount,
    flatTableCount,
    tableIssueCount,
    embeddedImageCount,
    nestedTableCount,
    puaCharCount,
    tableRecoveryCandidateCount,
    charCount,
    garbledRatio,
    emptyPageRatio,
    imageHeavyPages,
    droppedPages,
  };
}
