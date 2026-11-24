import { Form, Input, InputNumber, Select } from 'antd';
import type { RelationPropertyDefinition } from '../../../utils/graphRelationProperties';

export interface NodeConflictOption {
  doc_id: string;
  doc_title: string;
  doc_year?: number;
  value: string;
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
  basis_no_dict_code: '缺少标准字典编码（被码域闸门拦截）',
  no_evidence: '没有原文出处（AI 归纳，非照抄）',
  props_empty: '模板必填属性全部为空',
  low_fill: '属性填充率过低',
  name_only_class: '该类模板只声明名称/编码，内容维度不适用',
  unknown_type: '实体类别不在图谱模板声明中',
  empty_shell: '空壳：无编码、无出处、无属性、无关系',
  orphan_alias: '孤立别名（别名必须挂在实体上）',
  weak_quality: '抽取可信度很低',
  low_quality: '抽取可信度偏低',
  multi_doc_conflict: '多篇文档的属性值存在差异，建议点开详情确认采纳版本',
};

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
  nodeType: undefined as string | undefined,
  status: 'all' as 'all' | 'pending' | 'unsynced' | 'synced',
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

export function RelationPropertyFields({ fields }: { fields: RelationPropertyDefinition[] }) {
  return fields.map(field => (
    <Form.Item key={field.code} label={field.name} name={['properties', field.code]}>
      {field.type === 'number' || field.type === 'integer' ? (
        <InputNumber precision={field.type === 'integer' ? 0 : undefined} style={{ width: '100%' }} />
      ) : field.type === 'boolean' ? (
        <Select allowClear options={[{ value: true, label: '是' }, { value: false, label: '否' }]} />
      ) : field.type === 'select' && field.options?.length ? (
        <Select allowClear options={field.options.map(value => ({ value, label: value }))} />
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
