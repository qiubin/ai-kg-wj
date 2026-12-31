import type { DiffStatus, GeneratedRule, GeneratedRuleLeaf, StandardJudgment } from '../api/knowledge';

export const STRUCTURAL_RULE_BLOCK_FLAGS: Record<string, true> = {
  diff_negative_direction: true,
  diff_single_finding: true,
  diff_no_decision: true,
  rule_derived_measure: true,
  rule_structured_ecg_review: true,
  rule_non_initial: true,
  rule_subtype_only: true,
  rule_single_threshold: true,
  rule_diagnostic_threshold_narrowed: true,
  diff_optional_finding: true,
  rule_population_mismatch: true,
  rule_standard_invalid: true,
  rule_required_group: true,
  rule_scope_incomplete: true,
  rule_alternatives_changed: true,
  diff_reused_phrase: true,
  diff_duplicate_concept: true,
  diff_separate_findings: true,
  diff_test_performance: true,
  diff_threshold_mismatch: true,
  diff_unverified_finding: true,
  diff_scope_mismatch: true,
  diff_not_reproduced: true,
  diff_location_unverified: true,
  leaf_standard_missing: true,
  leaf_standard_rejected: true,
  upstream_edge_missing: true,
  upstream_edge_inactive: true,
};

export interface SimLeafInput {
  available: boolean;
  dir: string;
  value: number;
  refUpper: number;
  unit: string;
  refText: string;
}

export interface LeafEvalResult {
  matched: boolean | null; // null = 未回报/待查
  detail: string;
}

export interface RuleEvalSummary {
  triggered: boolean;
  diffStatus?: DiffStatus;
  supports?: string[];
  againsts?: string[];
  missingTests?: string[];
  leafResults: LeafEvalResult[];
  hitLeaves: number;
  unknownLeaves: number;
  groupHits: number;
  totalGroups: number;
  explanation: string;
}

const DIR_LABELS: Record<string, string> = {
  HIGH: '偏高',
  LOW: '偏低',
  POS: '阳性',
  NEG: '阴性',
  NORMAL: '正常',
};

/** 从 "0-0.04 ng/mL" 或 "3.5-9.5 ×10^9/L" 解析出参考上限与单位 */
export function parseReferenceRange(raw?: string): { lower: number; upper: number; unit: string } | null {
  if (!raw) return null;
  const m = raw.trim().match(/^([0-9]+(?:\.[0-9]+)?)\s*[-~～]\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/);
  if (m) {
    const lower = Number(m[1]);
    const upper = Number(m[2]);
    if (upper > 0) {
      return { lower, upper, unit: (m[3] || '').trim() };
    }
  }
  const m2 = raw.trim().match(/^[<≤]\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/);
  if (m2) {
    const upper = Number(m2[1]);
    if (upper > 0) return { lower: 0, upper, unit: (m2[2] || '').trim() };
  }
  return null;
}

export function isQuantitativeJudgment(j?: StandardJudgment, leaf?: GeneratedRuleLeaf): boolean {
  const kind = j?.kind;
  if (kind === 'percentile' || kind === 'uln_multiplier' || kind === 'absolute') return true;
  if (kind === 'direction' && leaf?.item_kind === 'lab' && parseReferenceRange(leaf.reference_range)) {
    const d = String(j?.direction || '').toUpperCase();
    return d === 'HIGH' || d === 'LOW';
  }
  return false;
}

export function buildPresetInputs(
  leaves: GeneratedRuleLeaf[],
  preset: 'positive' | 'missing_lab' | 'negative',
): Record<string, SimLeafInput> {
  const next: Record<string, SimLeafInput> = {};
  let missingApplied = false;

  leaves.forEach((leaf, idx) => {
    const key = leafKey(leaf, idx);
    const j = leaf.judgment || { kind: 'direction', direction: 'POS' };
    const parsedRef = parseReferenceRange(leaf.reference_range);
    const refUpper = parsedRef?.upper || 1.0;
    const refLower = parsedRef?.lower || 0;
    const unit = parsedRef?.unit || j.unit || '';
    const refText = leaf.reference_range || '';

    if (preset === 'missing_lab' && !missingApplied && (leaf.item_kind === 'lab' || idx === leaves.length - 1)) {
      missingApplied = true;
      next[key] = { available: false, dir: 'NORMAL', value: Number((refUpper * 0.5).toPrecision(2)), refUpper, unit, refText };
      return;
    }

    if (j.kind === 'percentile') {
      next[key] = {
        available: true,
        dir: preset === 'negative' ? 'NORMAL' : 'HIGH',
        value: Number(((preset === 'negative' ? 0.65 : 2.1) * refUpper).toPrecision(2)),
        refUpper,
        unit,
        refText,
      };
    } else if (j.kind === 'uln_multiplier') {
      const mult = Number(j.multiplier || 2);
      next[key] = {
        available: true,
        dir: 'HIGH',
        value: Number(((preset === 'negative' ? mult * 0.75 : mult + 0.8) * refUpper).toPrecision(3)),
        refUpper,
        unit,
        refText,
      };
    } else if (j.kind === 'absolute') {
      const thr = Number(j.value || 10);
      const op = j.operator || '>';
      const isLess = op === '<' || op === '<=';
      const hitVal = isLess ? Number(Math.max(0.1, thr * 0.7).toPrecision(3)) : Number((thr * 1.25).toPrecision(3));
      const missVal = isLess ? Number((thr * 1.3).toPrecision(3)) : Number(Math.max(0.1, thr * 0.75).toPrecision(3));
      next[key] = {
        available: true,
        dir: isLess ? 'LOW' : 'HIGH',
        value: preset === 'negative' ? missVal : hitVal,
        refUpper: thr,
        unit: j.unit || unit,
        refText,
      };
    } else if (parsedRef && leaf.item_kind === 'lab' && (j.direction === 'HIGH' || j.direction === 'LOW')) {
      const isLow = j.direction === 'LOW';
      const normalMid = Number(((refLower + refUpper) / 2 || refUpper * 0.5).toPrecision(2));
      const hitVal = isLow
        ? Number(Math.max(0.01, refLower * 0.7).toPrecision(2))
        : Number((refUpper * 1.8).toPrecision(2));
      next[key] = {
        available: true,
        dir: preset === 'negative' ? 'NORMAL' : String(j.direction),
        value: preset === 'negative' ? normalMid : hitVal,
        refUpper,
        unit,
        refText,
      };
    } else {
      const targetDir = String(j.direction || 'POS').toUpperCase();
      const opposite = targetDir === 'POS' ? 'NEG' : targetDir === 'NEG' ? 'POS' : 'NORMAL';
      next[key] = {
        available: true,
        dir: preset === 'negative' && idx === 0 ? opposite : targetDir,
        value: 1,
        refUpper: 1,
        unit,
        refText,
      };
    }
  });

  return next;
}

export function leafKey(leaf: GeneratedRuleLeaf, idx: number): string {
  // 鉴别诊断规则的多条叶子常来自同一条 DISEASE_HAS_DIFFERENTIAL 边（共享同一个 edge_id），
  // 必须纳入 leaf_role / lab_code / idx，避免多张模拟卡片串用同一个状态 key 导致“选一个影响其他”。
  const role = leaf.leaf_role || 'MATCH';
  const code = leaf.lab_code || leaf.lab_name || '';
  return `${role}:${code}:${leaf.edge_id || ''}:${idx}`;
}

export function evaluateLeaf(
  leaf: GeneratedRuleLeaf,
  input: SimLeafInput | undefined,
): LeafEvalResult {
  if (!input || !input.available) {
    return { matched: null, detail: '未查' };
  }
  const j = leaf.judgment || { kind: 'direction', direction: 'POS' };
  const parsedRef = parseReferenceRange(leaf.reference_range);
  const unitStr = input.unit ? ` ${input.unit}` : '';
  const refNote = input.refText ? `（参考 ${input.refText}）` : '';

  if (j.kind === 'direction') {
    const target = String(j.direction || 'POS').toUpperCase();
    if (leaf.item_kind === 'lab' && (target === 'HIGH' || target === 'LOW')) {
      // 与后端 evaluate_judgment 同口径：有参考区间按数值；没有区间看化验单自带的偏高 / 偏低标记，
      // 标记也没有才是待查——不得默认数值兜底
      if (!parsedRef) {
        const flagged = String(input.dir || '').toUpperCase();
        if (flagged !== 'HIGH' && flagged !== 'LOW') {
          return { matched: null, detail: '缺少参考上限' };
        }
        return { matched: flagged === target, detail: `当前：${DIR_LABELS[flagged] || flagged}` };
      }
      const val = Number(input.value);
      const matched = target === 'HIGH' ? val > parsedRef.upper : val < parsedRef.lower;
      return {
        matched,
        detail: `${val}${unitStr}${refNote}`,
      };
    }
    const actual = String(input.dir || '').toUpperCase();
    return {
      matched: actual === target,
      detail: `当前：${DIR_LABELS[actual] || actual || '未知'}`,
    };
  }
  const val = Number(input.value);
  if (j.kind === 'percentile') {
    // 回归：refUpper 缺失/0 = 待查，不再 Number(x||1) 默认兜底
    const refU = Number(input.refUpper);
    if (!refU || refU <= 0) {
      return { matched: null, detail: '缺少参考上限' };
    }
    return {
      matched: val > refU,
      detail: `${val}${unitStr}${refNote || `（上限 ${refU}）`}`,
    };
  }
  if (j.kind === 'uln_multiplier') {
    const refU = Number(input.refUpper);
    if (!refU || refU <= 0) {
      return { matched: null, detail: '缺少参考上限' };
    }
    const mult = Number(j.multiplier || 2);
    const cutoff = Number((mult * refU).toPrecision(4));
    return {
      matched: val > cutoff,
      detail: `${val}${unitStr}（需 >${cutoff}${unitStr}）`,
    };
  }
  if (j.kind === 'absolute') {
    const op = j.operator || '>';
    const thr = Number(j.value || 0);
    const u = j.unit ? ` ${j.unit}` : unitStr;
    const ok = op === '>' ? val > thr
      : op === '>=' ? val >= thr
      : op === '<' ? val < thr
      : val <= thr;
    return {
      matched: ok,
      detail: `${val}${u}（标准 ${op} ${thr}${u}）`,
    };
  }
  return { matched: false, detail: '未知标准' };
}

export function evaluateRule(
  rule: GeneratedRule,
  inputs: Record<string, SimLeafInput>,
  populationScope = '',
): RuleEvalSummary {
  const leaves = rule.condition.leaves || [];
  const isDiff = rule.rule_category === 'differential' || rule.condition.logic_mode === 'differential';
  const blocked = (rule.quality_flags || []).find((flag) => STRUCTURAL_RULE_BLOCK_FLAGS[flag]);
  const unconfirmed = rule.population_scope && rule.population_scope !== populationScope;
  if (blocked || unconfirmed) {
    const mandatory = isDiff && (rule.priority || rule.condition.priority) === 'MUST_RULE_OUT';
    return {
      triggered: mandatory,
      diffStatus: isDiff ? (mandatory ? 'MUST_RULE_OUT' : 'PENDING_CHECK') : undefined,
      supports: [], againsts: [], missingTests: [],
      leafResults: leaves.map(() => ({ matched: null, detail: '待核对依据' })),
      hitLeaves: 0, unknownLeaves: leaves.length, groupHits: 0,
      totalGroups: new Set(leaves.map((leaf, index) => leaf.group_no || index + 1)).size,
      explanation: (mandatory ? '高危必排，' : '') + (blocked
        ? '暂停判定，请核对规则条件及来源'
        : '暂停判定，需确认模拟患者符合适用人群'),
    };
  }
  if (isDiff) {
    const supports: string[] = [];
    const againsts: string[] = [];
    const missingTests: string[] = [];
    let ruleOutHits = 0;
    const leafResults: LeafEvalResult[] = leaves.map((leaf, i) => {
      const inp = inputs[leafKey(leaf, i)];
      const role = leaf.leaf_role || 'SUPPORT_TARGET';
      if (role === 'SUGGEST_TEST') {
        const done = Boolean(inp && inp.available);
        if (!done && leaf.lab_name && !missingTests.includes(leaf.lab_name)) {
          missingTests.push(leaf.lab_name);
        }
        return { matched: done ? true : null, detail: done ? '已完成该检查' : '尚未检查，建议补查' };
      }
      const res = evaluateLeaf(leaf, inp);
      if (res.matched === true) {
        if (role === 'RULE_OUT_TARGET') {
          ruleOutHits += 1;
          againsts.push(`${leaf.lab_name}（${res.detail}）`);
        } else {
          supports.push(`${leaf.lab_name}（${res.detail}）`);
        }
      } else if (res.matched === false) {
        if (role === 'SUPPORT_TARGET') {
          againsts.push(`${leaf.lab_name}未达标（${res.detail}）`);
        }
      } else if ((leaf.item_kind === 'lab' || leaf.item_kind === 'exam') && !missingTests.includes(leaf.lab_name)) {
        missingTests.push(leaf.lab_name);
      }
      return res;
    });
    const hitLeaves = supports.length + ruleOutHits;
    const unknownLeaves = leafResults.filter((r) => r.matched === null).length;
    const targetName = rule.target_disease_name || rule.condition.target_disease_name || rule.disease_name;
    const priority = String(rule.priority || rule.condition.priority || 'COMMON').toUpperCase();
    let diffStatus: DiffStatus;
    let triggered: boolean;
    let explanation: string;
    const required = Math.max(2, leaves.filter((l) => (l.leaf_role || 'SUPPORT_TARGET') === 'SUPPORT_TARGET').length);
    if (supports.length && ruleOutHits) {
      triggered = priority === 'MUST_RULE_OUT';
      diffStatus = triggered ? 'MUST_RULE_OUT' : 'PENDING_CHECK';
      explanation = '支持和排除依据同时命中，需人工核对。';
    } else if (supports.length > 0 && supports.length < required) {
      triggered = priority === 'MUST_RULE_OUT';
      diffStatus = triggered ? 'MUST_RULE_OUT' : 'PENDING_CHECK';
      explanation = `已满足 ${supports.length}/${required} 项支持条件，暂不判定。`;
      if (supports.length === 1) {
        supports.length = 0;
        againsts.length = 0;
      }
    } else if (supports.length >= required) {
      diffStatus = 'HIGH_SUSPICION';
      triggered = true;
      explanation = `命中支持「${targetName}」依据 ${supports.length} 项，建议重点考虑并鉴别。`;
    } else if (ruleOutHits > 0 && supports.length === 0) {
      diffStatus = 'LOW_LIKELIHOOD';
      triggered = false;
      explanation = `命中排除依据 ${ruleOutHits} 项，暂不支持「${targetName}」。`;
    } else if (priority === 'MUST_RULE_OUT' && ruleOutHits === 0) {
      diffStatus = 'MUST_RULE_OUT';
      triggered = true;
      explanation = `「${targetName}」为高危必排疾病，当前尚未充分排除${missingTests.length ? `，建议补查：${missingTests.join('、')}` : ''}。`;
    } else {
      diffStatus = 'PENDING_CHECK';
      triggered = false;
      explanation = missingTests.length
        ? `当前「${targetName}」依据尚不充分，建议补查：${missingTests.join('、')}。`
        : `当前未命中「${targetName}」关键鉴别证据。`;
    }
    return {
      triggered,
      diffStatus,
      supports,
      againsts,
      missingTests,
      leafResults,
      hitLeaves,
      unknownLeaves,
      groupHits: supports.length,
      totalGroups: leaves.length,
      explanation,
    };
  }

  const leafResults = leaves.map((leaf, i) => evaluateLeaf(leaf, inputs[leafKey(leaf, i)]));
  const hitLeaves = leafResults.filter((r) => r.matched === true).length;
  const unknownLeaves = leafResults.filter((r) => r.matched === null).length;

  const minHit = Math.max(1, Number(rule.min_hit || rule.condition.min_hit || (leaves.length === 1 ? 1 : 2)));
  const missingNames = leaves
    .filter((_, i) => leafResults[i].matched === null)
    .map((l) => l.lab_name);

  let triggered: boolean;
  let explanation: string;
  let groupHits = hitLeaves;
  let totalGroups = leaves.length;

  if (rule.condition.logic_mode === 'all_groups') {
    // 按组判定：每组（group_no）至少 1 叶命中，且所有组都满足才触发
    const groups = new Map<number, { names: string[]; hit: boolean }>();
    leaves.forEach((leaf, i) => {
      const no = leaf.group_no ?? i; // 未分组的叶各自视为独立组
      const g = groups.get(no) ?? { names: [], hit: false };
      g.names.push(leaf.lab_name);
      if (leafResults[i].matched === true) g.hit = true;
      groups.set(no, g);
    });
    const missed = [...groups.entries()].filter(([, g]) => !g.hit);
    triggered = groups.size > 0 && missed.length === 0;
    explanation = triggered
      ? `${groups.size} 组条件全部满足（共命中 ${hitLeaves}/${leaves.length} 项），触发「${rule.disease_name}」疑似推荐。`
      : `分组判定：${missed.length}/${groups.size} 组未满足（${missed.map(([no, g]) => `第${no}组：${g.names.join('、')}`).join('；')}），不触发推荐。`;
    groupHits = groups.size - missed.length;
    totalGroups = groups.size;
  } else {
    // 单项阈值、任选一项和组合规则均按已保存的门槛计算。
    triggered = hitLeaves >= minHit;
    explanation = triggered
      ? `已满足 ${hitLeaves}/${leaves.length} 项条件，触发「${rule.disease_name}」疑似推荐。`
      : missingNames.length > 0
      ? `当前满足 ${hitLeaves}/${minHit} 项；待查项：${missingNames.join('、')}。`
      : `当前仅满足 ${hitLeaves} 项（需至少 ${minHit} 项），不触发推荐。`;
  }

  return {
    triggered,
    leafResults,
    hitLeaves,
    unknownLeaves,
    groupHits,
    totalGroups,
    explanation,
  };
}
