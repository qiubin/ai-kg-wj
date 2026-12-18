import { expect, it } from 'vitest';
import type { ChunkItem, DocumentItem } from '../../types';
import {
  dedupeBlockingReasons,
  extractionBadge,
  extractionSummary,
  formatCharCount,
  getChunkExclusionReason,
  getChunkPageLabel,
  parseStatus,
  summarizeQuality,
} from '../documentQuality';

const doc = { status: 'parsed', chunk_count: 55 } as DocumentItem;

it('keeps parse completion independent of extraction quality and legacy indexing states', () => {
  for (const state of ['parsed', 'indexing', 'indexed']) expect(parseStatus(state).text).toBe('解析完成');
  expect(parseStatus('uploaded').text).toBe('待解析');
  expect(parseStatus('parsing').text).toBe('解析中');
  expect(parseStatus('failed').text).toBe('解析失败');
});

it('reports partial counts while preserving the extraction gate', () => {
  const partial = { ...doc, parse_quality: { extraction_scope: {
    mode: 'partial' as const, eligible_chunks: 40, excluded_chunks: 15, affected_pages: [2],
  } } };
  expect(extractionSummary(partial)).toEqual({
    text: '本次可使用 40/55 个切片，15 个切片未参与抽取', blocked: false, partial: true,
  });
  expect(extractionSummary({ ...partial, parse_quality: { ...partial.parse_quality, extraction_blocked: true } }).blocked).toBe(true);
  expect(extractionSummary({ ...partial, dropped_pages: [2] }).blocked).toBe(true);
});

it('does not claim unparsed or empty documents are available for extraction', () => {
  expect(extractionSummary({ ...doc, status: 'parsing' }).blocked).toBe(true);
  expect(extractionSummary({ ...doc, chunk_count: 0 }).blocked).toBe(true);
  expect(extractionSummary(doc).text).toBe('本次可使用全部 55 个切片');
});

it('derives clear exclusion reasons for both explicit and historical excluded chunks', () => {
  const base: ChunkItem = {
    id: 'c1', doc_id: 'd1', doc_title: 't', content: '正文', chunk_index: 1, page_no: 8, metadata: { extraction_eligible: false }, created_at: '',
  };
  expect(getChunkExclusionReason({ ...base, metadata: { extraction_eligible: false, exclusion_reason: '自定义原因' } })).toBe('自定义原因');
  for (const [code, label] of [['unrecognized_scan_pages', '扫描页'], ['nested_table_unrecovered', '嵌套表格']]) {
    expect(getChunkExclusionReason({ ...base, metadata: { extraction_eligible: false, review_reasons: [code] } })).toContain(label);
  }
  expect(getChunkExclusionReason({ ...base, metadata: { extraction_eligible: false, review_reasons: ['unresolved_table'] } }))
    .toContain('表格行列未验证');
  expect(getChunkExclusionReason({ ...base, content: '[TABLE] 表2 诊治中心', metadata: { extraction_eligible: false, content_type: 'table' } }))
    .toContain('表格尚未通过原文网格坐标校验');
  expect(getChunkExclusionReason({ ...base, content: '相关基因众多（表1），建议核对。' }))
    .toContain('图表引用');
  expect(getChunkExclusionReason({ ...base, metadata: { extraction_eligible: false, page_range: [12, 13] } }))
    .toContain('跨页');
  expect(getChunkPageLabel({ ...base, metadata: { page_range: [12, 13] } })).toBe('第 12-13 页');
});

it('summarizes parse quality metrics and excluded chunks cleanly', () => {
  const richDoc: DocumentItem = {
    ...doc,
    chunk_count: 126,
    source_page_count: 33,
    parse_quality: {
      page_count: 33,
      source_page_count: 33,
      processed_page_count: 33,
      coverage_ratio: 1,
      table_count: 15,
      text_block_count: 617,
      flat_table_count: 0,
      char_count: 99747,
      garbled_ratio: 0,
      empty_page_ratio: 0,
      image_heavy_pages: [5],
      extraction_scope: { mode: 'partial', eligible_chunks: 120, excluded_chunks: 6, affected_pages: [8, 12] },
    },
  };
  const chunks: ChunkItem[] = [
    { id: 'c1', doc_id: 'd1', doc_title: 't', content: 'A', chunk_index: 1, page_no: 8, metadata: { extraction_eligible: false }, created_at: '' },
    { id: 'c2', doc_id: 'd1', doc_title: 't', content: 'B', chunk_index: 2, page_no: 14, metadata: { extraction_eligible: false }, created_at: '' },
    { id: 'c3', doc_id: 'd1', doc_title: 't', content: 'C', chunk_index: 3, page_no: 2, metadata: { extraction_eligible: true }, created_at: '' },
  ];
  const m = summarizeQuality(richDoc, chunks);
  expect(m.sourcePages).toBe(33);
  expect(m.eligibleCount).toBe(120);
  expect(m.excludedCount).toBe(6);
  expect(m.excludedChunks).toHaveLength(2);
  expect(m.affectedPages).toEqual([8, 12, 14]);
  expect(m.tableCount).toBe(15);
  expect(m.imageHeavyPages).toEqual([5]);
  expect(formatCharCount(m.charCount)).toBe('9.97 万字');
});

it('reports zero eligible chunks when document is globally blocked without scope', () => {
  const blockedDoc: DocumentItem = {
    ...doc,
    filename: 'broken.pdf',
    chunk_count: 20,
    dropped_pages: [2],
    parse_quality: {
      extraction_blocked: true,
      blocking_reasons: ['缺失或未成功解析第 2 页'],
      table_count: 2,
      flat_table_count: 0,
      issues: [{ code: 'missing_table_numbers', message: '数值差异', page_no: 1 }],
    },
  };
  const chunks: ChunkItem[] = [
    { id: 'c1', doc_id: 'd1', doc_title: 't', content: '正文内容', chunk_index: 0, page_no: 1, metadata: {}, created_at: '' },
  ];
  const m = summarizeQuality(blockedDoc, chunks);
  expect(m.eligibleCount).toBe(0);
  expect(m.excludedCount).toBe(20);
  expect(m.eligiblePercent).toBe(0);
  expect(m.eligibleCharRatio).toBe(0);
  expect(m.tableIssueCount).toBe(1);
  expect(dedupeBlockingReasons(blockedDoc)).toEqual(['缺失或未成功解析第 2 页']);
  expect(extractionBadge(blockedDoc)?.text).toBe('暂不可抽');
});

it('treats docx and non-paginated docs accurately and builds list badges', () => {
  const docxDoc: DocumentItem = {
    ...doc,
    filename: 'guideline.docx',
    chunk_count: 10,
    parse_quality: {
      page_numbers_known: false,
      embedded_image_count: 3,
      nested_table_count: 2,
      needs_review: true,
      issues: [{ code: 'docx_embedded_images', message: '文档包含 3 处内嵌图片' }],
    },
  };
  const m = summarizeQuality(docxDoc, []);
  expect(m.isPaginated).toBe(false);
  expect(m.sourcePages).toBeNull();
  expect(m.embeddedImageCount).toBe(3);
  expect(m.nestedTableCount).toBe(2);
  expect(extractionBadge(docxDoc)).toMatchObject({ text: '可抽 · 待复核', color: 'gold' });
  expect(extractionBadge(doc)).toMatchObject({ text: '全部可抽', color: 'green' });
});
