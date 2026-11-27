import { BasisStandard, GeneratedRule, JudgmentKind, StandardJudgment } from '../../../api/knowledge';

export const STATUS_META: Record<string, { color: string; label: string }> = {
  pending: { color: 'gold', label: '待审核' },
  stale: { color: 'orange', label: '待重新确认' },
  active: { color: 'green', label: '已通过' },
  rejected: { color: 'default', label: '不采用' },
};

export const REVIEW_SOURCE_LABELS: Record<string, { color: string; label: string }> = {
  auto: { color: 'cyan', label: '系统自动通过' },
  human: { color: 'geekblue', label: '人工通过' },
};

export function reviewSource(reviewedBy?: string | null) {
  return REVIEW_SOURCE_LABELS[reviewedBy || ''] || null;
}

export const KIND_META: Record<string, { color: string; label: string }> = {
  lab: { color: 'geekblue', label: '检验' },
  exam: { color: 'cyan', label: '检查' },
  symptom: { color: 'purple', label: '症状' },
};

/** 通俗直白的异常判断描述（去掉“口径/ULN”等晦涩词） */
export function plainJudgmentText(j?: StandardJudgment, itemKind?: string): string {
  if (!j) return '异常 / 阳性';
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

export interface DiseaseBucket {
  diseaseCode: string;
  diseaseName: string;
  rules: GeneratedRule[];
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
