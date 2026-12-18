import { STRUCTURAL_RULE_BLOCK_FLAGS } from '../../../utils/ruleEvaluator';
import { BasisStandard, DiffStatus, GeneratedRule, JudgmentKind, LeafRole, StandardJudgment } from '../../../api/knowledge';

export const STATUS_META: Record<string, { color: string; label: string }> = {
  pending: { color: 'gold', label: '待审核' },
  stale: { color: 'orange', label: '待重新确认' },
  active: { color: 'green', label: '已通过' },
  rejected: { color: 'default', label: '不采用' },
};

export const REVIEW_SOURCE_LABELS: Record<string, { color: string; label: string }> = {
  auto: { color: 'cyan', label: '自动通过' },
  human: { color: 'geekblue', label: '人工通过' },
};

export function reviewSource(reviewedBy?: string | null) {
  return REVIEW_SOURCE_LABELS[reviewedBy || ''] || null;
}

export const KIND_META: Record<string, { color: string; label: string }> = {
  lab: { color: 'geekblue', label: '检验依据' },
  exam: { color: 'cyan', label: '检查依据' },
  symptom: { color: 'purple', label: '症状' },
};

export const LEAF_ROLE_META: Record<LeafRole, { color: string; bg: string; border: string; label: string }> = {
  MATCH: { color: '#1d4ed8', bg: '#eff6ff', border: '#bfdbfe', label: '触发依据' },
  SUPPORT_TARGET: { color: '#15803d', bg: '#f0fdf4', border: '#bbf7d0', label: '支持该病' },
  RULE_OUT_TARGET: { color: '#0369a1', bg: '#f0f9ff', border: '#bae6fd', label: '排除该病' },
  SUGGEST_TEST: { color: '#c2410c', bg: '#fff7ed', border: '#fed7aa', label: '建议补查' },
};

export const DIFF_STATUS_META: Record<DiffStatus, { color: string; label: string }> = {
  HIGH_SUSPICION: { color: 'warning', label: '倾向考虑' },
  MUST_RULE_OUT: { color: 'error', label: '高危必排待查' },
  LOW_LIKELIHOOD: { color: 'default', label: '暂不支持' },
  PENDING_CHECK: { color: 'processing', label: '待补查' },
};

/** 通俗直白的异常判断描述（去掉“口径/ULN”等晦涩词） */
export function plainJudgmentText(j?: StandardJudgment, itemKind?: string): string {
  if (!j) return '异常 / 阳性';
  if (j.derived_measure === 'saturation') return '饱和度待核对';
  if (j.kind === 'review') return j.derived_measure === 'z_score' ? 'Z 值待核对' : '比值待核对';
  if (j.kind === 'direction') {
    const d = String(j.direction || 'POS').toUpperCase();
    if (itemKind === 'symptom') return d === 'NEG' ? '无此症状' : '有此症状';
    if (itemKind === 'exam') return d === 'NEG' ? '阴性' : '检查提示阳性';
    if (d === 'HIGH') return '高于正常上限（偏高 ↑）';
    if (d === 'LOW') return '低于正常下限（偏低 ↓）';
    if (d === 'POS') return '阳性（+）';
    if (d === 'NEG') return '阴性（-）';
    return d;
  }
  if (j.kind === 'uln_multiplier') {
    return `超过医院正常上限 ${j.multiplier ?? 2} 倍`;
  }
  if (j.kind === 'percentile') {
    return `高于正常上限（第 ${j.percentile ?? 99} 百分位）`;
  }
  if (j.kind === 'absolute') {
    const opMap: Record<string, string> = { '>': '大于', '>=': '大于等于', '<': '小于', '<=': '小于等于' };
    const opText = opMap[j.operator || '>'] || j.operator || '大于';
    const unit = j.unit ? ` ${j.unit}` : '';
    return `${opText} ${j.value}${unit}`;
  }
  return '异常';
}

/** 解释正常参考范围来源 */
export function normalRangeExplain(j?: StandardJudgment, itemKind?: string): string {
  if (itemKind === 'symptom') return '从病历文本自动识别症状';
  if (itemKind === 'exam') return '从检查报告识别该阳性结论';
  if (j?.kind === 'absolute') return '指南固定数值标准（全国通用）';
  return '自动取各医院化验单自带正常范围，无需维护';
}

export function errDetail(e: unknown): string {
  if (e && typeof e === 'object' && 'response' in e) {
    // axios 错误固定结构 response.data.detail，接口约定的错误载荷
    const resp = (e as { response: { data?: { detail?: unknown } } }).response;
    const detail = resp?.data?.detail;
    if (typeof detail === 'string' && detail) return detail;
  }
  return e instanceof Error ? e.message : String(e);
}

// A graph edge may have distinct standards for several patient populations.
export function candidateKey(item: { edge_id?: string | null; standard_id?: string | null }): string {
  return item.standard_id ? `standard:${item.standard_id}` : String(item.edge_id || '');
}

export function isRuleApprovable(rule: GeneratedRule): boolean {
  return !(rule.quality_flags || []).some((f) => STRUCTURAL_RULE_BLOCK_FLAGS[f]);
}

export function canBatchApprove(rule: GeneratedRule): boolean {
  return isRuleApprovable(rule) && !rule.blocking_reasons?.length && !rule.quality_flags?.length;
}

export function isStandardBlocked(s: BasisStandard): boolean {
  return Boolean(
    s.quality_flags?.some(
      (f) => f === 'derived_measure_requires_context' || f === 'standard_source_invalid',
    ),
  );
}

export interface StandardFilterState {
  keyword: string;
  nameOnly?: boolean;
  itemKind?: 'lab' | 'exam';
  populationScope?: string;
  status?: BasisStandard['status'];
  blockFilter?: 'normal' | 'blocked' | 'review';
}

export function filterBasisStandards(
  standards: BasisStandard[],
  filter: StandardFilterState,
): BasisStandard[] {
  const q = filter.keyword.trim().toLowerCase();
  return standards.filter((s) => {
    if (filter.itemKind && s.item_kind !== filter.itemKind) return false;
    if (filter.populationScope) {
      const scope = s.population_scope || '__general__';
      if (scope !== filter.populationScope) return false;
    }
    if (filter.status && s.status !== filter.status) return false;
    if (filter.blockFilter) {
      const blocked = isStandardBlocked(s);
      const hasWarning = !blocked && Boolean(s.blocking_reasons?.length);
      if (filter.blockFilter === 'blocked' && !blocked) return false;
      if (filter.blockFilter === 'review' && !hasWarning) return false;
      if (filter.blockFilter === 'normal' && (blocked || hasWarning)) return false;
    }
    if (q) {
      if (filter.nameOnly) {
        if (!String(s.item_name || '').toLowerCase().includes(q)) return false;
      } else {
        const haystack = [
          s.item_name,
          s.item_code,
          s.evidence_text,
          s.source_name,
          s.judgment_text,
          plainJudgmentText(s.judgment, s.item_kind),
          s.reference_range,
          s.population_scope_label,
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
    }
    return true;
  });
}

export interface DiseaseBucket {
  diseaseCode: string;
  diseaseName: string;
  rules: GeneratedRule[];
  suspectedRules: GeneratedRule[];
  differentialRules: GeneratedRule[];
  rulesByCategory: Record<string, GeneratedRule[]>;
  standards: BasisStandard[];
  pendingCount: number;
}

export interface JudgmentFormValues {
  kind: JudgmentKind;
  direction?: string;
  percentile?: number;
  multiplier?: number;
  operator?: string;
  value?: number;
  unit?: string;
  reference_range?: string;
}

export interface WireItem {
  d: string;
  state: 'hit' | 'unknown' | 'miss';
}
