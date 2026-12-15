import { expect, it } from 'vitest';
import type { GeneratedRule } from '../../../../api/knowledge';
import { isRuleApprovable, plainJudgmentText } from '../shared';

it('keeps a derived measurement out of the ordinary threshold display', () => {
  expect(plainJudgmentText({ kind: 'review', derived_measure: 'z_score' })).toBe('Z 值待核对');
  expect(plainJudgmentText({ kind: 'review', derived_measure: 'ratio' })).toBe('比值待核对');
  expect(plainJudgmentText({ kind: 'absolute', operator: '>=', value: 15, unit: 'mm' })).toContain('15 mm');
});

it('does not offer direct approval when the server requires correction', () => {
  for (const flag of ['diff_negative_direction', 'diff_single_finding', 'rule_derived_measure', 'diff_no_decision']) {
    expect(isRuleApprovable({ quality_flags: [flag] } as GeneratedRule)).toBe(false);
  }
  expect(isRuleApprovable({ quality_flags: ['must_rule_out_requires_human_review'] } as GeneratedRule)).toBe(true);
});
