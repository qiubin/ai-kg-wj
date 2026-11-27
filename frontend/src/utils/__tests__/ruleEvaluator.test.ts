import { describe, expect, it } from 'vitest';
import type { GeneratedRule, GeneratedRuleLeaf } from '../../api/knowledge';
import {
  buildPresetInputs,
  evaluateLeaf,
  evaluateRule,
  leafKey,
  parseReferenceRange,
  type SimLeafInput,
} from '../ruleEvaluator';

const leaf = (over: Partial<GeneratedRuleLeaf>): GeneratedRuleLeaf => ({
  lab_code: 'LAB',
  lab_name: '检验项',
  item_kind: 'lab',
  ...over,
} as GeneratedRuleLeaf);

const input = (over: Partial<SimLeafInput>): SimLeafInput => ({
  available: true,
  dir: 'NORMAL',
  value: 1,
  refUpper: 1,
  unit: 'mg/L',
  refText: '0-1 mg/L',
  ...over,
});

describe('parseReferenceRange', () => {
  it('解析区间与单位', () => {
    expect(parseReferenceRange('3.5-9.5 ×10^9/L')).toEqual({ lower: 3.5, upper: 9.5, unit: '×10^9/L' });
    expect(parseReferenceRange('0 ~ 0.04 ng/mL')).toEqual({ lower: 0, upper: 0.04, unit: 'ng/mL' });
  });
  it('解析 "<上限" 形式', () => {
    expect(parseReferenceRange('<40 U/L')).toEqual({ lower: 0, upper: 40, unit: 'U/L' });
    expect(parseReferenceRange('≤5')).toEqual({ lower: 0, upper: 5, unit: '' });
  });
  it('无法解析时返回 null', () => {
    expect(parseReferenceRange(undefined)).toBeNull();
    expect(parseReferenceRange('阴性')).toBeNull();
    expect(parseReferenceRange('0-0')).toBeNull(); // 上限为 0 视为非法
    expect(parseReferenceRange('1-2-3')).toEqual({ lower: 1, upper: 2, unit: '-3' });
    expect(parseReferenceRange('见备注')).toBeNull();
  });
});

describe('evaluateLeaf', () => {
  it('未回报 / 无输入 -> matched=null（待查）', () => {
    const l = leaf({ judgment: { kind: 'direction', direction: 'POS' } });
    expect(evaluateLeaf(l, undefined).matched).toBeNull();
    expect(evaluateLeaf(l, input({ available: false })).matched).toBeNull();
  });

  it('direction + 化验项 + 参考区间：按数值判定偏高/偏低', () => {
    const l = leaf({ reference_range: '3.5-9.5', judgment: { kind: 'direction', direction: 'HIGH' } });
    expect(evaluateLeaf(l, input({ value: 10 })).matched).toBe(true);
    expect(evaluateLeaf(l, input({ value: 5 })).matched).toBe(false);
    const low = leaf({ reference_range: '3.5-9.5', judgment: { kind: 'direction', direction: 'LOW' } });
    expect(evaluateLeaf(low, input({ value: 2 })).matched).toBe(true);
    expect(evaluateLeaf(low, input({ value: 5 })).matched).toBe(false);
  });

  it('direction 非化验项（或无方向阈值语义）：按方向字符串判定', () => {
    const pos = leaf({ item_kind: 'exam', judgment: { kind: 'direction', direction: 'POS' } });
    expect(evaluateLeaf(pos, input({ dir: 'POS' })).matched).toBe(true);
    expect(evaluateLeaf(pos, input({ dir: 'NEG' })).matched).toBe(false);
  });

  it('direction 化验项缺参考上限：按化验单的方向标记判定，标记也没有才是待查（与后端同口径）', () => {
    const l = leaf({ reference_range: '阴性', judgment: { kind: 'direction', direction: 'HIGH' } });
    // 化验单标了偏高就命中、标了偏低就不命中：不看数值，也不发假上限
    expect(evaluateLeaf(l, input({ dir: 'HIGH', value: 99 })).matched).toBe(true);
    expect(evaluateLeaf(l, input({ dir: 'LOW', value: 99 })).matched).toBe(false);
    const unknown = evaluateLeaf(l, input({ dir: 'NORMAL', value: 99 }));
    expect(unknown.matched).toBeNull();
    expect(unknown.detail).toBe('缺少参考上限');
  });

  it('percentile：按输入参考上限判定', () => {
    const l = leaf({ judgment: { kind: 'percentile' } });
    expect(evaluateLeaf(l, input({ value: 2, refUpper: 1.5 })).matched).toBe(true);
    expect(evaluateLeaf(l, input({ value: 1.2, refUpper: 1.5 })).matched).toBe(false);
  });

  it('uln_multiplier：按倍数阈值判定', () => {
    const l = leaf({ judgment: { kind: 'uln_multiplier', multiplier: 3 } });
    expect(evaluateLeaf(l, input({ value: 6.1, refUpper: 2 })).matched).toBe(true);
    expect(evaluateLeaf(l, input({ value: 5.9, refUpper: 2 })).matched).toBe(false);
  });

  it('absolute：支持 > >= < <= 四种运算符', () => {
    const mk = (op: string) => leaf({ judgment: { kind: 'absolute', operator: op, value: 10 } });
    expect(evaluateLeaf(mk('>'), input({ value: 10.1 })).matched).toBe(true);
    expect(evaluateLeaf(mk('>'), input({ value: 10 })).matched).toBe(false);
    expect(evaluateLeaf(mk('>='), input({ value: 10 })).matched).toBe(true);
    expect(evaluateLeaf(mk('<'), input({ value: 9 })).matched).toBe(true);
    expect(evaluateLeaf(mk('<='), input({ value: 10 })).matched).toBe(true);
  });
});

const rule = (
  leaves: GeneratedRuleLeaf[],
  minHit?: number,
  logicMode?: 'k_of_n' | 'all_groups',
): GeneratedRule => ({
  rule_id: 'r1',
  disease_name: '测试病',
  min_hit: minHit,
  condition: { logic: 'AND', leaves, min_hit: minHit, logic_mode: logicMode },
} as unknown as GeneratedRule);

describe('evaluateRule', () => {
  const mkLeaf = (dir: string) =>
    leaf({ item_kind: 'exam', lab_name: `项目${dir}`, judgment: { kind: 'direction', direction: dir } });
  const mkInput = (dir: string, available = true): SimLeafInput => input({ dir, available, unit: '' });

  it('min_hit 默认至少 2：单条命中不触发', () => {
    const r = rule([mkLeaf('POS'), mkLeaf('NEG')]);
    const res = evaluateRule(r, { [leafKey(r.condition.leaves[0], 0)]: mkInput('POS') });
    expect(res.triggered).toBe(false);
    expect(res.hitLeaves).toBe(1);
    expect(res.explanation).toContain('待查项');
  });

  it('满足 min_hit 时触发并给出解释', () => {
    const r = rule([mkLeaf('POS'), mkLeaf('NEG')]);
    const res = evaluateRule(r, {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS'),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NEG'),
    });
    expect(res.triggered).toBe(true);
    expect(res.hitLeaves).toBe(2);
    expect(res.explanation).toContain('测试病');
  });

  it('min_hit 可覆盖默认值 2', () => {
    const r = rule([mkLeaf('POS'), mkLeaf('NEG'), mkLeaf('POS')], 3);
    const inputs = {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS'),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NEG'),
    };
    expect(evaluateRule(r, inputs).triggered).toBe(false);
    inputs[leafKey(r.condition.leaves[2], 2)] = mkInput('POS');
    expect(evaluateRule(r, inputs).triggered).toBe(true);
  });

  it('待查项计入 unknownLeaves 且不视为命中', () => {
    const r = rule([mkLeaf('POS'), mkLeaf('NEG'), mkLeaf('POS')], 3);
    const res = evaluateRule(r, {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS', false),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NEG'),
      [leafKey(r.condition.leaves[2], 2)]: mkInput('POS'),
    });
    expect(res.unknownLeaves).toBe(1);
    expect(res.hitLeaves).toBe(2);
    expect(res.triggered).toBe(false);
    expect(res.explanation).toContain('待查项');
  });

  it('all_groups：组内 OR——同组两叶一命中即该组满足（单组全满足触发）', () => {
    const leaves = [
      mkLeaf('POS'),
      mkLeaf('NEG'),
    ].map((l, i) => ({ ...l, group_no: 1, lab_name: `组1项${i}` }));
    const r = rule(leaves, undefined, 'all_groups');
    const res = evaluateRule(r, {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS'),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NORMAL'),
    });
    // 组内 OR：第二叶未命中不影响第 1 组满足；仅一个组且满足 → 触发
    expect(res.triggered).toBe(true);
    expect(res.totalGroups).toBe(1);
    expect(res.groupHits).toBe(1);
  });

  it('all_groups：两组一组未命中 -> 不触发', () => {
    const leaves = [
      { ...mkLeaf('POS'), group_no: 1, lab_name: '组1项' },
      { ...mkLeaf('NEG'), group_no: 2, lab_name: '组2项' },
    ];
    const r = rule(leaves, undefined, 'all_groups');
    const res = evaluateRule(r, {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS'),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NORMAL'), // 第 2 组无人命中
    });
    expect(res.triggered).toBe(false);
    expect(res.totalGroups).toBe(2);
    expect(res.groupHits).toBe(1);
    expect(res.explanation).toContain('分组判定');
  });

  it('all_groups：两组各一叶命中 -> 触发', () => {
    const leaves = [
      { ...mkLeaf('POS'), group_no: 1 },
      { ...mkLeaf('NEG'), group_no: 2 },
    ];
    const r = rule(leaves, undefined, 'all_groups');
    const res = evaluateRule(r, {
      [leafKey(r.condition.leaves[0], 0)]: mkInput('POS'),
      [leafKey(r.condition.leaves[1], 1)]: mkInput('NEG'),
    });
    expect(res.triggered).toBe(true);
    expect(res.totalGroups).toBe(2);
    expect(res.groupHits).toBe(2);
    expect(res.explanation).toContain('测试病');
  });
});

describe('buildPresetInputs', () => {
  it('negative 预设不会全命中', () => {
    const leaves = [
      leaf({ item_kind: 'exam', judgment: { kind: 'direction', direction: 'POS' } }),
      leaf({ item_kind: 'exam', judgment: { kind: 'direction', direction: 'NEG' } }),
    ];
    const inputs = buildPresetInputs(leaves, 'negative');
    const res = evaluateRule(rule(leaves), inputs);
    expect(res.triggered).toBe(false);
  });
  it('positive 预设应可触发（默认 min_hit=2）', () => {
    const leaves = [
      leaf({ item_kind: 'exam', judgment: { kind: 'direction', direction: 'POS' } }),
      leaf({ item_kind: 'exam', judgment: { kind: 'direction', direction: 'NEG' } }),
    ];
    const inputs = buildPresetInputs(leaves, 'positive');
    expect(evaluateRule(rule(leaves), inputs).triggered).toBe(true);
  });
  it('missing_lab 预设产生待查项', () => {
    const leaves = [
      leaf({ item_kind: 'lab', judgment: { kind: 'direction', direction: 'HIGH' }, reference_range: '0-10' }),
      leaf({ item_kind: 'lab', judgment: { kind: 'direction', direction: 'LOW' }, reference_range: '0-10' }),
    ];
    const inputs = buildPresetInputs(leaves, 'missing_lab');
    const res = evaluateRule(rule(leaves), inputs);
    expect(res.unknownLeaves).toBeGreaterThanOrEqual(1);
  });
});
