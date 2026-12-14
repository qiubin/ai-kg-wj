import { expect, it } from 'vitest';
import type { DocumentItem } from '../../types';
import { extractionSummary, parseStatus } from '../documentQuality';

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
