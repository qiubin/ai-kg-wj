import { Form, Input, InputNumber, Select } from 'antd';
import type { RelationPropertyDefinition } from '../../../utils/graphRelationProperties';

export interface NodeConflictOption {
  doc_id: string;
  doc_title: string;
  doc_year?: number;
  value: string;
}

export interface NodeConflictResolution {
  signature?: string;
  decision: 'select' | 'merge' | 'unresolved' | 'human';
  resolved_by?: 'ai' | 'human';
  value?: string;
  primary_doc_id?: string;
  adopted_doc_ids?: string[];
  recommended_doc_id?: string;
  reason?: string;
  candidates?: NodeConflictOption[];
  resolved_at?: string;
}

export interface NodeSourceSnapshot {
  doc_id: string;
  doc_title: string;
  doc_year?: number;
  name?: string;
  dict_term_code?: string;
  properties?: Record<string, unknown>;
  evidence?: Record<string, unknown>;
  quality_score?: number;
  source_section?: string;
  updated_at?: string;
}

/** 合并交互消费的节点行最小形状（表格行来自宽松列表，按此断言）。 */
export interface MergeNodeRow {
  id: string;
  name: string;
  doc_id?: string | null;
  label: string;
  status?: string;
  /** 字典归属（kg_nodes.dict_code / dict_name / dict_term_code），审查抽屉要显示 */
  dict_code?: string;
  dict_name?: string;
  dict_term_code?: string;
  /** 质量分与分项（kg_nodes.quality_score / score_detail_json），审查抽屉展示用 */
  quality_score?: number | null;
  score_detail?: unknown;
  /** 全局唯一节点的多文档来源与属性冲突信息 */
  source_doc_ids?: string[];
  source_count?: number;
  conflicts?: Record<string, NodeConflictOption[]>;
  conflict_resolutions?: Record<string, NodeConflictResolution>;
  sources?: NodeSourceSnapshot[];
}

export interface GraphRelationDefinition {
  code: string;
  name: string;
  source: string;
  target: string;
  properties: RelationPropertyDefinition[];
}

export const CUSTOM_RELATION = '__custom_relation__';

/** 从 axios/Error 里取出可读消息（外部输入，逐层取窄类型）。 */
export function errorText(err: unknown): string {
  if (typeof err !== 'object' || err === null) return String(err);
  if ('response' in err && typeof err.response === 'object' && err.response !== null) {
    const data = 'data' in err.response ? err.response.data : undefined;
    if (typeof data === 'object' && data !== null && 'detail' in data && typeof data.detail === 'string') {
      return data.detail;
    }
  }
  if ('message' in err && typeof err.message === 'string' && err.message) return err.message;
  return String(err);
}

export const PALETTE = [
  { text: '#1677FF', bg: '#E6F4FF', border: '#91CAFF' },
  { text: '#52C41A', bg: '#F6FFED', border: '#B7EB8F' },
  { text: '#FA8C16', bg: '#FFF7E6', border: '#FFD591' },
  { text: '#722ED1', bg: '#F9F0FF', border: '#D3ADF7' },
  { text: '#EB2F96', bg: '#FFF0F6', border: '#FFADD2' },
  { text: '#13C2C2', bg: '#E6FFFB', border: '#87E8DE' },
  { text: '#F5222D', bg: '#FFF1F0', border: '#FFA39E' },
  { text: '#FAAD14', bg: '#FFFBE6', border: '#FFE58F' },
  { text: '#A0D911', bg: '#FCFFE6', border: '#EAFF8F' },
  { text: '#2F54EB', bg: '#F0F5FF', border: '#ADC6FF' },
];

export const DEFAULT_LABEL_MAP: Record<string, string> = {
  Disease: '疾病',
  Symptom: '症状',
  Drug: '药品',
  Check: '检查',
  Inspection: '检验',
  Treatment: '治疗',
  Surgery: '手术',
  Cause: '病因',
  Department: '科室',
  Population: '人群',
  BodyPart: '部位',
  Anatomy: '解剖部位',
  Microorganism: '病原微生物',
  DiagnosticCriteria: '诊断标准',
  SideEffect: '不良反应',
  Contraindication: '禁忌证',
  Complication: '并发症',
  Prevention: '预防',
  Prognosis: '预后',
  Pathology: '病理',
  Gene: '基因',
  Indicator: '指标',
  Standard: '标准',
  Guideline: '指南',
  Other: '其他',
};

export const COMMON_PROP_LABELS: Record<string, string> = {
  aliasSynonym: '别名 / 同义词',
  aliases: '别名',
  diagnosticCriteria: '诊断标准',
  symptoms: '临床表现 / 症状',
  symptom: '症状',
  definition: '疾病定义',
  overview: '概述',
  etiology: '病因',
  pathogenesis: '发病机制',
  complications: '并发症',
  differentialDiagnosis: '鉴别诊断',
  treatment: '治疗原则 / 方案',
  treatmentPrinciple: '治疗原则',
  medication: '用药方案',
  examination: '检查项目',
  laboratory: '检验项目',
  prognosis: '预后',
  prevention: '预防',
  epidemiology: '流行病学',
  classification: '分型 / 分级',
  department: '就诊科室',
  population: '好发人群',
  code: '标准编码',
  icd10: 'ICD-10 编码',
  engName: '英文名称',
  evidence_text: '原文依据',
};

export const getCatColor = (cat: string) => {
  if (!cat) return PALETTE[0];
  let hash = 0;
  for (let i = 0; i < cat.length; i++) hash = cat.charCodeAt(i) + ((hash << 5) - hash);
  return PALETTE[Math.abs(hash) % PALETTE.length];
};

export const formatTime = (v?: string) => (v ? String(v).replace('T', ' ').slice(0, 19) : '—');

// 质量标记 -> 可读文案（后端抽取期产出的可疑原因；分低不等于不合格，
// 只表示“这几项没拿到”）
export const GRAPH_QUALITY_FLAG_LABELS: Record<string, string> = {
  no_code: '没有标准编码',
  non_codable: '该类别无标准编码体系（无需编码）',
  dict_conflict: '名称匹配到多个不同字典码，需人工指定标准编码',
  dict_suggested: '名称是字典里某个更长词条的一部分（如「心电图」之于「动态心电图」），不自动挂码，由字典补充审核确认',
  invalid_entity_name: '实体名称格式异常或为泛化短语',
  basis_no_dict_code: '缺少标准字典编码（需补字典码或补充同义词）',
  basis_endpoint_no_code: '关联依据节点缺少标准字典编码',
  drug_is_precondition: '用药是引文中的前提，需核对是否为适应证',
  drug_is_risk_prevention: '引文描述治疗期间的风险预防，需核对适应证',
  non_clinical_recommendation: '引文是检查名称、报告字段或能力表，无法单独证明推荐',
  other_disease_section: '原文描述其他疾病，请核对主体',
  treatment_complication_attribution: '原文描述手术或治疗并发症，请核对归属',
  image_condition_missing: '影像阈值缺少遗传背景或人群条件',
  image_secondary_cause: '引文可能描述其他原因导致的影像表现',
  plan_strategy_mismatch: '引文中的控制策略与方案不一致',
  operation_as_context: '引文描述操作期间的注意事项，需核对操作推荐',
  multiple_dose_scopes: '引文涉及多种剂量，需核对适用范围',
  multiple_grade_scopes: '同一引文出现不同推荐等级，请核对各自适用条件',
  intervention_unverified: '引句中未核实干预对象或其别名',
  truncated_source_scope: '引句可能截掉前提、否定或例外，需核对完整原文',
  verifier_partial: '独立复核仅支持部分陈述',
  verifier_conflict: '独立复核发现原文矛盾',
  verifier_unknown: '独立复核未能确认',
  table_row_scope_unverified: '表格首列限定条件缺失或未保留',
  diagram_branch_unverified: '流程图分支需要核对完整路径',
  ambiguous_source_scope: '同一引句出现在不同章节或不同表格行',
  scope_logic_mismatch: '原文与条件的且、或关系或分组不一致',
  scope_logic_ambiguous: '同一层混用且、或，需核对分组',
  scope_exception_mismatch: '排除条件与原文不一致',
  scope_bound_mismatch: '阈值、单位或所属指标与原文不一致',
  scope_interval_mismatch: '区间或时间窗与原文不一致',
  multiple_claims: '同一关系有多条独立陈述，请逐条核对人群、条件和等级',
  population_unverified: '人群缺少直接引文或章节依据',
  positive_recommendation_negated: '原文否定该正向推荐',
  recommendation_uncertain: '仅提示慎用、疗效不确定或证据不足',
  condition_unverified: '条件包含原文未支持的限定范围或阈值',
  multiple_condition_scopes: '多个条件需拆开核对适用范围和等级',
  recommendation_condition_missing: '原文包含适用前提，推荐关系未记录该条件',
  plan_phase_unverified: '引文未明确方案所限定的诊疗阶段',
  plan_population_unverified: '引文未明确方案适用的分型或合并情况',
  plan_prevention_unverified: '引文未明确该操作或治疗属于所述预防方案',
  relation_source_split: '引文跨越两处原文，请分别核对衔接与适用范围',
  preoperative_evaluation_only: '原文建议术前评估，不能直接作为手术推荐',
  operation_plan_scope: '药物方案与操作推荐的归属需核对',
  basis_no_direction: '缺少升高/降低或阳性/阴性方向',
  basis_direction_contradicts_quote: '抽取方向与原文符号/表述矛盾',
  basis_evidence_mismatch: '原文引句未直接出现当前病种名（可能为上位词或跨章节归属）',
  basis_negation_context: '原文包含否定/排除/鉴别语境',
  basis_treatment_context: '出自手术/消融/终末期治疗章节，非首诊诊断依据',
  basis_no_evidence: '缺少原文引句依据',
  basis_evidence_unaligned: '引句未精确对齐到原文切片',
  no_evidence: '没有原文出处（AI 归纳，非照抄）',
  no_relation_evidence: '该关系缺少原文引句出处',
  endpoint_missing: '关系的起点或终点节点缺失',
  direction_mismatch: '关系两端实体类型与模板方向不匹配',
  unknown_relation_type: '关系类型不在图谱模板声明中',
  props_empty: '模板必填属性全部为空',
  low_fill: '属性填充率过低',
  name_only_class: '该类模板只声明名称/编码，内容维度不适用',
  unknown_type: '实体类别不在图谱模板声明中',
  empty_shell: '空壳：无编码、无出处、无属性、无关系',
  orphan_alias: '孤立别名（别名必须挂在实体上）',
  weak_quality: '抽取可信度很低',
  low_quality: '抽取可信度偏低',
  unattached: '未挂接到主病种',
  multi_doc_conflict: '多篇文档的属性值存在差异，建议点开审核确认采纳版本',
  differential_ref_node: '由鉴别诊断关系引入的轻量疾病端点（完整知识需另行抽指南）',
  diff_self_loop: '鉴别诊断不能指向当前疾病本身',
  diff_endpoint_no_code: '鉴别目标疾病缺少标准 ICD10 字典码（CDSS 按码关联可能失效）',
  diff_no_evidence: '鉴别诊断关系缺少指南原文引句',
  diff_evidence_unaligned: '鉴别诊断引句未精确对齐到原文切片',
  diff_no_key_points: '鉴别诊断缺少核心鉴别要点和区分检查/检验',
};

export interface IssueTagInfo {
  key: string;
  label: string;
  desc: string;
  severity: 'error' | 'warn';
}

const SHORT_ISSUE_META: Record<string, { label: string; severity: 'error' | 'warn' }> = {
  basis_no_dict_code: { label: '缺字典码', severity: 'error' },
  basis_endpoint_no_code: { label: '缺字典码', severity: 'error' },
  dict_conflict: { label: '字典多码冲突', severity: 'error' },
  invalid_entity_name: { label: '名称异常', severity: 'error' },
  no_code: { label: '缺标准码', severity: 'warn' },
  drug_is_precondition: { label: '用药前提', severity: 'warn' },
  drug_is_risk_prevention: { label: '风险预防', severity: 'warn' },
  non_clinical_recommendation: { label: '缺推荐依据', severity: 'error' },
  other_disease_section: { label: '疾病归属', severity: 'error' },
  treatment_complication_attribution: { label: '并发症归属', severity: 'error' },
  image_condition_missing: { label: '缺适用条件', severity: 'error' },
  image_secondary_cause: { label: '继发原因', severity: 'warn' },
  plan_strategy_mismatch: { label: '策略不符', severity: 'warn' },
  operation_as_context: { label: '操作语境', severity: 'warn' },
  multiple_dose_scopes: { label: '剂量范围', severity: 'warn' },
  multiple_grade_scopes: { label: '多组等级', severity: 'warn' },
  intervention_unverified: { label: '对象未证实', severity: 'warn' },
  truncated_source_scope: { label: '引句截断', severity: 'warn' },
  verifier_partial: { label: '部分支持', severity: 'warn' },
  verifier_conflict: { label: '复核冲突', severity: 'warn' },
  verifier_unknown: { label: '复核未确认', severity: 'warn' },
  table_row_scope_unverified: { label: '表格条件', severity: 'warn' },
  diagram_branch_unverified: { label: '流程图分支', severity: 'warn' },
  ambiguous_source_scope: { label: '引句多义', severity: 'warn' },
  scope_logic_mismatch: { label: '逻辑不符', severity: 'warn' },
  scope_logic_ambiguous: { label: '分组不明', severity: 'warn' },
  scope_exception_mismatch: { label: '排除条件', severity: 'warn' },
  scope_bound_mismatch: { label: '阈值不符', severity: 'warn' },
  scope_interval_mismatch: { label: '区间不符', severity: 'warn' },
  multiple_claims: { label: '多条陈述', severity: 'warn' },
  population_unverified: { label: '人群未证实', severity: 'warn' },
  positive_recommendation_negated: { label: '原文否定', severity: 'warn' },
  recommendation_uncertain: { label: '推荐不明确', severity: 'warn' },
  condition_unverified: { label: '条件未证实', severity: 'warn' },
  multiple_condition_scopes: { label: '多组条件', severity: 'warn' },
  recommendation_condition_missing: { label: '缺少适用条件', severity: 'warn' },
  plan_phase_unverified: { label: '诊疗阶段', severity: 'warn' },
  plan_population_unverified: { label: '适用人群', severity: 'warn' },
  plan_prevention_unverified: { label: '预防目的', severity: 'warn' },
  relation_source_split: { label: '分段引文', severity: 'warn' },
  preoperative_evaluation_only: { label: '仅术前评估', severity: 'warn' },
  operation_plan_scope: { label: '方案归属', severity: 'warn' },
  basis_no_direction: { label: '缺方向/极性', severity: 'error' },
  basis_direction_contradicts_quote: { label: '方向冲突', severity: 'error' },
  basis_evidence_mismatch: { label: '原句未提该病名', severity: 'warn' },
  basis_negation_context: { label: '含否定语境', severity: 'warn' },
  basis_treatment_context: { label: '手术/终末期语境', severity: 'warn' },
  basis_no_evidence: { label: '缺原文依据', severity: 'warn' },
  basis_evidence_unaligned: { label: '原文未对齐', severity: 'warn' },
  no_evidence: { label: '缺原文依据', severity: 'warn' },
  no_relation_evidence: { label: '缺关系原文', severity: 'warn' },
  endpoint_missing: { label: '端点缺失', severity: 'error' },
  direction_mismatch: { label: '方向错配', severity: 'error' },
  unknown_relation_type: { label: '未声明关系', severity: 'error' },
  props_empty: { label: '属性为空', severity: 'warn' },
  low_fill: { label: '属性偏少', severity: 'warn' },
  unknown_type: { label: '类别未声明', severity: 'error' },
  empty_shell: { label: '空壳节点', severity: 'error' },
  orphan_alias: { label: '孤立别名', severity: 'warn' },
  weak_quality: { label: '可信度偏低', severity: 'warn' },
  low_quality: { label: '可信度偏低', severity: 'warn' },
  unattached: { label: '未挂接主病种', severity: 'warn' },
  diff_self_loop: { label: '鉴别自环', severity: 'error' },
  diff_endpoint_no_code: { label: '鉴别病缺ICD码', severity: 'error' },
  diff_no_evidence: { label: '缺鉴别原文', severity: 'warn' },
  diff_evidence_unaligned: { label: '鉴别原文未对齐', severity: 'warn' },
  diff_no_key_points: { label: '缺鉴别要点', severity: 'warn' },
};

const IGNORED_INFO_FLAGS = new Set(['name_only_class', 'non_codable', 'multi_doc_conflict', 'dict_suggested', 'differential_ref_node']);

export function parseQualityFlags(raw?: unknown): string[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.map(String).filter(Boolean);
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.map(String).filter(Boolean) : [];
    } catch {
      return [];
    }
  }
  return [];
}

/** 将节点或关系的 quality_flags 转为去重、短标签可读的问题清单，直接展示具体缺什么。 */
export function extractIssueTags(rawFlags?: unknown): IssueTagInfo[] {
  const flags = parseQualityFlags(rawFlags);
  const out: IssueTagInfo[] = [];
  const seenLabels = new Set<string>();
  // 缺字典码同时带 no_code 时，保留更明确的「缺字典码」避免重复刷屏
  const hasStrictNoCode = flags.includes('basis_no_dict_code') || flags.includes('basis_endpoint_no_code');
  for (const f of flags) {
    if (IGNORED_INFO_FLAGS.has(f)) continue;
    if (hasStrictNoCode && f === 'no_code') continue;
    const meta = SHORT_ISSUE_META[f];
    const label = meta?.label || GRAPH_QUALITY_FLAG_LABELS[f] || f;
    if (seenLabels.has(label)) continue;
    seenLabels.add(label);
    out.push({
      key: f,
      label,
      desc: GRAPH_QUALITY_FLAG_LABELS[f] || label,
      severity: meta?.severity || 'warn',
    });
  }
  return out;
}

/** 审核优先级：数值越小越可疑（与后端 list_generated 的排序口径一致）。 */
export function riskRank(row: { quality_flags?: unknown }): number {
  const raw = typeof row.quality_flags === 'string'
    ? row.quality_flags
    : JSON.stringify(row.quality_flags ?? []);
  if (raw.includes('unknown_type')) return 0;
  if (raw.includes('orphan_alias')) return 1;
  if (raw.includes('props_empty')) return 2;
  if (raw.includes('no_evidence')) return 3;
  if (raw.includes('no_code')) return 4;
  return 5;
}

export function CatPill({ value, labelMap }: { value: string; labelMap?: Record<string, string> }) {
  const displayText = labelMap?.[value] || DEFAULT_LABEL_MAP[value] || value;
  const c = getCatColor(value);
  return (
    <span style={{ padding: '2px 10px', borderRadius: 99, fontSize: 12, fontWeight: 600, background: c.bg, color: c.text, border: `1px solid ${c.border}` }}>
      {displayText}
    </span>
  );
}

export const DEFAULT_FILTERS = {
  keyword: '',
  nodeType: 'Disease' as string | undefined,
  status: 'all' as 'all' | 'pending' | 'unsynced' | 'synced' | 'rejected' | 'unattached',
  aiUncertain: false,
  docId: undefined as string | undefined,
};
// 质量分单一事实来源：后端 _graph_node_quality 落库时算好的存储分
// （0~1，身份/内容/证据加权；边数不参与）。展示/排序/均值全部读它。
export const storedScore = (node: { quality_score?: number | null } | null | undefined) =>
  Math.round((typeof node?.quality_score === 'number' ? node.quality_score : 1) * 100);

// 分项明细：后端 score_detail_json 原样返回（identity/content/evidence，
// content 为 null 表示该类模板没有必填属性、内容维度不适用）。旧数据
// 没有这列时返回 null，界面只显示总分，不猜公式。
export const scoreDetail = (node: { score_detail?: unknown } | null | undefined) => {
  const d = node?.score_detail;
  if (!d || typeof d !== 'object') return null;
  const detail = d as {
    score?: number;
    identity?: number;
    content?: number | null;
    evidence?: number;
    content_expected?: number;
    content_filled?: number;
  };
  return typeof detail.score === 'number' ? detail : null;
};

const RELATION_PROP_OPTION_LABELS: Record<string, string> = {
  HIGH: 'HIGH（升高 / 增高）',
  LOW: 'LOW（降低 / 下降）',
  POS: 'POS（阳性 / 存在）',
  NEG: 'NEG（阴性 / 无）',
  ABNORMAL: 'ABNORMAL（异常）',
  DIAGNOSTIC: 'DIAGNOSTIC（诊断依据）',
  SUPPORT: 'SUPPORT（支持依据）',
  MONITOR: 'MONITOR（监测指标）',
  MUST_RULE_OUT: 'MUST_RULE_OUT（高危必排）',
  COMMON: 'COMMON（常见鉴别）',
};

const KNOWN_RELATION_PROP_SCHEMAS: Record<string, RelationPropertyDefinition> = {
  direction: { code: 'direction', name: '变化方向 (direction)', type: 'select', options: ['HIGH', 'LOW', 'POS', 'NEG', 'ABNORMAL'] },
  polarity: { code: 'polarity', name: '检查极性 (polarity)', type: 'select', options: ['POS', 'NEG'] },
  role: { code: 'role', name: '依据角色 (role)', type: 'select', options: ['DIAGNOSTIC', 'SUPPORT', 'MONITOR'] },
  strength: { code: 'strength', name: '强度权重 (strength)', type: 'number' },
  reference_range: { code: 'reference_range', name: '参考范围 (reference_range)', type: 'string' },
  evidence_text: { code: 'evidence_text', name: '依据原文 (evidence_text)', type: 'textarea' },
  source_name: { code: 'source_name', name: '出处章节 (source_name)', type: 'string' },
  priority: { code: 'priority', name: '鉴别优先级 (priority)', type: 'select', options: ['MUST_RULE_OUT', 'COMMON'] },
  overlap_points: { code: 'overlap_points', name: '共同表现 (overlap_points)', type: 'string' },
  diff_points: { code: 'diff_points', name: '核心鉴别要点 (diff_points)', type: 'textarea' },
  key_tests: { code: 'key_tests', name: '关键区分检查/检验 (key_tests)', type: 'string' },
};

const BUILTIN_RELATION_PROPERTIES: Record<string, string[]> = {
  DISEASE_HAS_LAB_BASIS: ['direction', 'role', 'strength', 'reference_range', 'evidence_text', 'source_name'],
  DISEASE_HAS_EXAM_BASIS: ['polarity', 'role', 'strength', 'evidence_text', 'source_name'],
  DISEASE_HAS_DIFFERENTIAL: ['priority', 'overlap_points', 'diff_points', 'key_tests', 'evidence_text', 'source_name'],
};

/** 合并模板属性 + 依据关系内置契约属性 + 当前关系已有的扩展属性，确保编辑关系弹窗永不空壳。 */
export function buildEditableRelationFields(
  relation: { relation_type?: string; properties?: Record<string, unknown>; issue_flags?: string[] } | undefined,
  templateFields: RelationPropertyDefinition[] = [],
): RelationPropertyDefinition[] {
  if (!relation) return templateFields;
  const byCode = new Map<string, RelationPropertyDefinition>();
  for (const field of templateFields) {
    if (field.code) byCode.set(field.code, field);
  }
  const relType = String(relation.relation_type || '').trim();
  for (const code of BUILTIN_RELATION_PROPERTIES[relType] || []) {
    if (!byCode.has(code) && KNOWN_RELATION_PROP_SCHEMAS[code]) {
      byCode.set(code, KNOWN_RELATION_PROP_SCHEMAS[code]);
    }
  }
  const missingEvidence = relation.issue_flags?.some((flag) => flag === 'basis_no_evidence' || flag === 'no_relation_evidence');
  if (missingEvidence && !byCode.has('evidence_text')) {
    byCode.set('evidence_text', KNOWN_RELATION_PROP_SCHEMAS.evidence_text);
  }
  for (const [key, val] of Object.entries(relation.properties || {})) {
    const code = String(key || '').trim();
    if (!code || byCode.has(code)) continue;
    if (KNOWN_RELATION_PROP_SCHEMAS[code]) {
      byCode.set(code, KNOWN_RELATION_PROP_SCHEMAS[code]);
    } else {
      const inferredType =
        typeof val === 'number'
          ? 'number'
          : typeof val === 'boolean'
            ? 'boolean'
            : String(val ?? '').length > 40
              ? 'textarea'
              : 'string';
      byCode.set(code, { code, name: code, type: inferredType });
    }
  }
  return [...byCode.values()];
}

export function RelationPropertyFields({ fields }: { fields: RelationPropertyDefinition[] }) {
  return fields.map(field => (
    <Form.Item key={field.code} label={field.name} name={['properties', field.code]}>
      {field.type === 'number' || field.type === 'integer' ? (
        <InputNumber precision={field.type === 'integer' ? 0 : undefined} style={{ width: '100%' }} />
      ) : field.type === 'boolean' ? (
        <Select allowClear options={[{ value: true, label: '是' }, { value: false, label: '否' }]} />
      ) : field.type === 'select' && field.options?.length ? (
        <Select
          allowClear
          options={field.options.map(value => ({ value, label: RELATION_PROP_OPTION_LABELS[value] || value }))}
        />
      ) : field.type === 'textarea' ? (
        <Input.TextArea autoSize={{ minRows: 2, maxRows: 6 }} />
      ) : (
        <Input />
      )}
    </Form.Item>
  ));
}

export function relationPropertyValues(
  fields: RelationPropertyDefinition[], values: Record<string, unknown> = {},
  previous: Record<string, unknown> = {},
) {
  const properties = { ...previous };
  for (const { code } of fields) {
    const value = values[code];
    if (value == null || (typeof value === 'string' && !value.trim())) {
      delete properties[code];
    } else {
      properties[code] = typeof value === 'string' ? value.trim() : value;
    }
  }
  return properties;
}
