import { describe, expect, it } from 'vitest';
import {
  extractOptionSearchText,
  filterSelectOptionByLabel,
  SEARCHABLE_SELECT,
} from '../selectSearch';

describe('extractOptionSearchText', () => {
  it('prefers label over children and handles string/number', () => {
    expect(extractOptionSearchText({ label: 'ICD10 疾病', children: '其他' })).toBe('ICD10 疾病');
    expect(extractOptionSearchText({ label: 42 })).toBe('42');
  });

  it('falls back to children for string, number, and mixed arrays', () => {
    expect(extractOptionSearchText({ children: '已启用' })).toBe('已启用');
    expect(extractOptionSearchText({ children: 100 })).toBe('100');
    expect(extractOptionSearchText({ children: ['疾病', ' (', 12, ')', null, undefined, {}] })).toBe('疾病 (12)');
  });

  it('returns empty string for undefined or non-text values', () => {
    expect(extractOptionSearchText(undefined)).toBe('');
    expect(extractOptionSearchText({})).toBe('');
    expect(extractOptionSearchText({ label: { text: 'obj' } })).toBe('');
  });
});

describe('filterSelectOptionByLabel', () => {
  it('returns true for empty or whitespace-only queries', () => {
    expect(filterSelectOptionByLabel('', { label: 'ICD10 疾病' })).toBe(true);
    expect(filterSelectOptionByLabel('   ', { label: 'ICD10 疾病' })).toBe(true);
    expect(filterSelectOptionByLabel('', undefined)).toBe(true);
  });

  it('matches Chinese substrings', () => {
    expect(filterSelectOptionByLabel('疾病', { label: 'ICD10 疾病' })).toBe(true);
    expect(filterSelectOptionByLabel('检验', { label: '检验项目指标' })).toBe(true);
  });

  it('matches English substrings case-insensitively', () => {
    expect(filterSelectOptionByLabel('icd', { label: 'ICD10 疾病' })).toBe(true);
    expect(filterSelectOptionByLabel('ICD10', { label: 'icd10 疾病' })).toBe(true);
  });

  it('trims leading and trailing whitespace around queries', () => {
    expect(filterSelectOptionByLabel('  药品  ', { label: '药品' })).toBe(true);
  });

  it('returns false when query does not match or option is undefined', () => {
    expect(filterSelectOptionByLabel('手术', { label: '药品' })).toBe(false);
    expect(filterSelectOptionByLabel('药品', undefined)).toBe(false);
  });

  it('matches children fallback when label is absent and ignores opaque value', () => {
    expect(filterSelectOptionByLabel('已启用', { children: '已启用' })).toBe(true);
    expect(filterSelectOptionByLabel('检查', { children: ['检查', '项目'] })).toBe(true);
    expect(filterSelectOptionByLabel('uuid-123', { label: '心衰指南', value: 'uuid-123' })).toBe(false);
  });

  it('exposes SEARCHABLE_SELECT config with optionFilterProp label', () => {
    expect(SEARCHABLE_SELECT.optionFilterProp).toBe('label');
    expect(SEARCHABLE_SELECT.filterOption).toBe(filterSelectOptionByLabel);
  });
});
