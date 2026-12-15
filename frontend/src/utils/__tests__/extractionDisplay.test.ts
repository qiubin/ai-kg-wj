import { describe, expect, it } from 'vitest';
import { jobSummary } from '../extractionDisplay';

describe('jobSummary', () => {
  it('uses extraction totals and retains the excluded chunk warning', () => {
    expect(jobSummary('success', '完成：items=0 sections=0 nodes=319(active=174 pending=0 rejected=45) rels=447（已隔离 25 个切片）'))
      .toBe('319 个节点 · 447 条关系 · 已隔离 25 个切片');
  });
  it('keeps zero counts and avoids inferring missing totals', () => {
    expect(jobSummary('success', 'nodes=0')).toBe('0 个节点');
    expect(jobSummary('success', null)).toBe('抽取完成');
  });
  it('keeps failure details and translates running stages', () => {
    expect(jobSummary('failed', '解析超时')).toBe('解析超时');
    expect(jobSummary('parsing')).toBe('解析中');
    expect(jobSummary('extracting', 'saving graph results')).toBe('抽取中');
  });
});
