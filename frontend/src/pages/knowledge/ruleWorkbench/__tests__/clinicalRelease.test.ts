import { evaluateRule } from '../../../../utils/ruleEvaluator';
import { expect, it } from 'vitest';
import type { BasisStandard, GeneratedRule } from '../../../../api/knowledge';
import {
  canBatchApprove,
  candidateKey,
  filterBasisStandards,
  isRuleApprovable,
  isStandardBlocked,
  plainJudgmentText,
} from '../shared';

it('separates blocked clues, individual review and batch approval', () => {
  for (const flag of ['diff_separate_findings', 'diff_duplicate_concept', 'diff_not_reproduced',
    'diff_threshold_mismatch', 'diff_test_performance', 'diff_scope_mismatch', 'diff_unverified_finding',
    'rule_scope_incomplete', 'rule_alternatives_changed']) {
    const rule = { quality_flags: [flag] } as GeneratedRule;
    expect(isRuleApprovable(rule)).toBe(false);
    expect(canBatchApprove(rule)).toBe(false);
  }
  const review = { quality_flags: ['diff_combination_review'] } as GeneratedRule;
  expect(isRuleApprovable(review)).toBe(true);
  expect(canBatchApprove(review)).toBe(false);
  expect(canBatchApprove({ quality_flags: [] } as unknown as GeneratedRule)).toBe(true);
});

it('keeps a derived measurement out of the ordinary threshold display', () => {
  expect(plainJudgmentText({ kind: 'review', derived_measure: 'z_score' })).toBe('Z 值待核对');
  expect(plainJudgmentText({ kind: 'review', derived_measure: 'ratio' })).toBe('比值待核对');
  expect(plainJudgmentText({ kind: 'absolute', operator: '>=', value: 15, unit: 'mm' })).toContain('15 mm');
});

it('does not offer direct approval when the server requires correction', () => {
  for (const flag of ['diff_negative_direction', 'diff_single_finding', 'rule_derived_measure', 'diff_no_decision', 'rule_population_mismatch', 'rule_standard_invalid', 'rule_required_group']) {
    expect(isRuleApprovable({ quality_flags: [flag] } as GeneratedRule)).toBe(false);
  }
  expect(isRuleApprovable({ quality_flags: ['must_rule_out_requires_human_review'] } as GeneratedRule)).toBe(true);
});

it('keeps two scoped standards on one graph edge distinct', () => {
  const edge = { edge_id: 'edge' };
  expect(candidateKey(edge)).toBe('edge');
  expect(candidateKey({ ...edge, standard_id: 'adult' })).not.toBe(candidateKey({ ...edge, standard_id: 'child' }));
});

it('holds an unsafe rule even when only local simulation is available', () => {
  const rule = {
    quality_flags: ['rule_standard_invalid'],
    condition: { leaves: [], logic_mode: 'k_of_n' },
  } as unknown as GeneratedRule;
  expect(evaluateRule(rule, {}).explanation).toContain('暂停判定');
  expect(evaluateRule(rule, {}).triggered).toBe(false);
  expect(plainJudgmentText({ kind: 'review', derived_measure: 'saturation' })).toBe('饱和度待核对');
});

it('filters basis standards by keyword, kind, population, status and block state', () => {
  const standards = [
    {
      id: 's1',
      item_kind: 'exam',
      item_code: 'ecg_qt',
      item_name: 'Q波和正向T波同时出现',
      population_scope: 'adult',
      population_scope_label: '成人',
      judgment: { kind: 'direction', direction: 'POS' },
      judgment_text: '阳性',
      evidence_text: '如果同一导联Q波和正向T波同时出现',
      status: 'pending',
      quality_flags: ['derived_measure_requires_context'],
      blocking_reasons: ['指标或分支条件尚未完整表达，不能直接启用'],
    },
    {
      id: 's2',
      item_kind: 'exam',
      item_code: 'sam',
      item_name: 'SAM征',
      population_scope: 'child',
      population_scope_label: '儿童',
      judgment: { kind: 'direction', direction: 'POS' },
      judgment_text: '阳性',
      evidence_text: '二尖瓣前叶收缩期前向运动(SAM征)阳性',
      status: 'active',
      quality_flags: [],
      blocking_reasons: [],
    },
    {
      id: 's3',
      item_kind: 'lab',
      item_code: 'bnp',
      item_name: 'BNP',
      population_scope: '',
      population_scope_label: '通用',
      judgment: { kind: 'direction', direction: 'HIGH' },
      judgment_text: '升高',
      evidence_text: '心衰患者BNP升高',
      status: 'pending',
      quality_flags: ['attribution_uncertain'],
      blocking_reasons: ['引句提到别的病种人群，归属待确认'],
    },
  ] as unknown as BasisStandard[];

  expect(isStandardBlocked(standards[0])).toBe(true);
  expect(isStandardBlocked(standards[1])).toBe(false);
  expect(isStandardBlocked(standards[2])).toBe(false);

  expect(filterBasisStandards(standards, { keyword: 'SAM' }).map((s) => s.id)).toEqual(['s2']);
  expect(filterBasisStandards(standards, { keyword: 'SAM', nameOnly: true }).map((s) => s.id)).toEqual(['s2']);
  expect(filterBasisStandards(standards, { keyword: '心衰', nameOnly: true }).map((s) => s.id)).toEqual([]);
  expect(filterBasisStandards(standards, { keyword: '', itemKind: 'lab' }).map((s) => s.id)).toEqual(['s3']);
  expect(filterBasisStandards(standards, { keyword: '', populationScope: '__general__' }).map((s) => s.id)).toEqual(['s3']);
  expect(filterBasisStandards(standards, { keyword: '', populationScope: 'adult' }).map((s) => s.id)).toEqual(['s1']);
  expect(filterBasisStandards(standards, { keyword: '', status: 'active' }).map((s) => s.id)).toEqual(['s2']);
  expect(filterBasisStandards(standards, { keyword: '', blockFilter: 'blocked' }).map((s) => s.id)).toEqual(['s1']);
  expect(filterBasisStandards(standards, { keyword: '', blockFilter: 'normal' }).map((s) => s.id)).toEqual(['s2']);
  expect(filterBasisStandards(standards, { keyword: '', blockFilter: 'review' }).map((s) => s.id)).toEqual(['s3']);
});
