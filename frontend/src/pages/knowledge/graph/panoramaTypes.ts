import type {
  DiseaseSubgraphResponse,
  SubgraphEdge,
  SubgraphNode,
  SubgraphRule,
  SubgraphStandard,
} from '../../../api/knowledge';

export interface DimensionMeta {
  key: string;
  label: string;
  shortLabel: string;
  color: string;
  bg: string;
  border: string;
  order: number;
}

/** 简洁克制的临床维度与视觉色板（Apple / Google 极简柔和色系） */
export const DIMENSION_CONFIG: DimensionMeta[] = [
  { key: 'plan', label: '治疗方案', shortLabel: '治疗方案', color: '#5856D6', bg: '#F4F3FF', border: '#C7C6F7', order: 1 },
  { key: 'basis', label: '诊断依据与规则', shortLabel: '诊断依据', color: '#00897B', bg: '#EFFAF8', border: '#99DFD8', order: 2 },
  { key: 'drug', label: '用药与剂量', shortLabel: '用药方案', color: '#1A73E8', bg: '#EFF6FF', border: '#A8CBFA', order: 3 },
  { key: 'treatment_op', label: '治疗与手术', shortLabel: '治疗手术', color: '#248A3D', bg: '#F0FAF2', border: '#A3DEB0', order: 4 },
  { key: 'exam_image', label: '检查检验与影像', shortLabel: '检查影像', color: '#7B61FF', bg: '#F5F3FF', border: '#C9BEFF', order: 5 },
  { key: 'symptom', label: '临床症状', shortLabel: '症状', color: '#D97706', bg: '#FFF9EB', border: '#FCD58B', order: 6 },
  { key: 'complication', label: '并发症', shortLabel: '并发症', color: '#D93025', bg: '#FEF2F1', border: '#F6ACA7', order: 7 },
  { key: 'guide_other', label: '指南评估与其他', shortLabel: '指南其他', color: '#5F6368', bg: '#F5F5F7', border: '#D2D2D7', order: 8 },
];

export const DIMENSION_MAP: Record<string, DimensionMeta> = Object.fromEntries(
  DIMENSION_CONFIG.map((d) => [d.key, d]),
);

/** 节点类别在 Neo4j 顶部标签栏中的临床排序优先级 */
export const LABEL_CLINICAL_ORDER: Record<string, number> = {
  TREATMENT_PALN: 1,
  TreatmentPlan: 1,
  LabBasis: 2,
  ExamBasis: 3,
  Drug: 4,
  DosageRegimen: 5,
  PopulationStratum: 6,
  AdverseReaction: 7,
  Operation: 8,
  Treatment: 9,
  EXAM_PLAN: 10,
  Check: 11,
  LabCheck: 12,
  Imageology: 13,
  Symptom: 14,
  Complication: 15,
  AssessmentScale: 16,
  RehabPrescription: 17,
  NursingIntervention: 18,
  CLINICAL_GUIDELINES: 19,
  TREATMENT_MANAGEMENT: 20,
  Alias: 21,
};

/** 节点类别配色（Apple + Google 柔和高级圆球配色，白字高可读） */
export interface NodeVisualStyle {
  color: string;
  border: string;
  textColor: string;
  shortName: string;
  group: string;
}

export const LABEL_VISUAL_MAP: Record<string, NodeVisualStyle> = {
  Disease: { color: '#0071E3', border: '#005BB5', textColor: '#FFFFFF', shortName: '疾病', group: 'root' },
  TREATMENT_PALN: { color: '#5856D6', border: '#4240B8', textColor: '#FFFFFF', shortName: '治疗方案', group: 'plan' },
  TreatmentPlan: { color: '#5856D6', border: '#4240B8', textColor: '#FFFFFF', shortName: '治疗方案', group: 'plan' },
  Drug: { color: '#1A73E8', border: '#1558B0', textColor: '#FFFFFF', shortName: '药品', group: 'drug' },
  DosageRegimen: { color: '#0288D1', border: '#0268A1', textColor: '#FFFFFF', shortName: '用药方案', group: 'drug' },
  PopulationStratum: { color: '#5C6BC0', border: '#3F4EA0', textColor: '#FFFFFF', shortName: '适用人群', group: 'drug' },
  AdverseReaction: { color: '#C5221F', border: '#9A1816', textColor: '#FFFFFF', shortName: '不良反应', group: 'drug' },
  LabBasis: { color: '#00897B', border: '#00695C', textColor: '#FFFFFF', shortName: '检验依据', group: 'basis' },
  ExamBasis: { color: '#0F9D8A', border: '#0B7A6B', textColor: '#FFFFFF', shortName: '检查依据', group: 'basis' },
  Treatment: { color: '#248A3D', border: '#1B6B2E', textColor: '#FFFFFF', shortName: '治疗', group: 'treatment_op' },
  Operation: { color: '#1E8E3E', border: '#156A2E', textColor: '#FFFFFF', shortName: '手术', group: 'treatment_op' },
  EXAM_PLAN: { color: '#6E56CF', border: '#553FB0', textColor: '#FFFFFF', shortName: '检查方案', group: 'exam_image' },
  Check: { color: '#7B61FF', border: '#5D44D9', textColor: '#FFFFFF', shortName: '检查', group: 'exam_image' },
  LabCheck: { color: '#8E44AD', border: '#6C3285', textColor: '#FFFFFF', shortName: '检验', group: 'exam_image' },
  Imageology: { color: '#9B5DE5', border: '#7B3FC4', textColor: '#FFFFFF', shortName: '影像', group: 'exam_image' },
  Symptom: { color: '#D97706', border: '#B45309', textColor: '#FFFFFF', shortName: '症状', group: 'symptom' },
  Complication: { color: '#D93025', border: '#A9221A', textColor: '#FFFFFF', shortName: '并发症', group: 'complication' },
  CLINICAL_GUIDELINES: { color: '#5F6368', border: '#3C4043', textColor: '#FFFFFF', shortName: '临床指南', group: 'guide_other' },
  TREATMENT_MANAGEMENT: { color: '#6E6E73', border: '#4A4A4F', textColor: '#FFFFFF', shortName: '治疗管理', group: 'guide_other' },
  AssessmentScale: { color: '#00796B', border: '#005A4F', textColor: '#FFFFFF', shortName: '评估量表', group: 'guide_other' },
  RehabPrescription: { color: '#2E7D32', border: '#1F5A22', textColor: '#FFFFFF', shortName: '康复处方', group: 'guide_other' },
  NursingIntervention: { color: '#1976D2', border: '#125599', textColor: '#FFFFFF', shortName: '护理措施', group: 'guide_other' },
  Alias: { color: '#7A7A7A', border: '#575757', textColor: '#FFFFFF', shortName: '别名', group: 'guide_other' },
  __STANDARD__: { color: '#00897B', border: '#00695C', textColor: '#FFFFFF', shortName: '单项标准', group: 'basis' },
  __RULE__: { color: '#D97706', border: '#B45309', textColor: '#FFFFFF', shortName: '组合规则', group: 'basis' },
};

export function getNodeVisual(label: string): NodeVisualStyle {
  return (
    LABEL_VISUAL_MAP[label] || {
      color: '#475569',
      border: '#334155',
      textColor: '#FFFFFF',
      shortName: label || '节点',
      group: 'guide_other',
    }
  );
}

export function getDimensionKey(label: string): string {
  return getNodeVisual(label).group;
}

export type InspectorSelection =
  | { kind: 'none' }
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  | { kind: 'standard'; id: string }
  | { kind: 'rule'; id: string }
  | { kind: 'cluster'; clusterKey: string; title: string; parentId: string; memberIds: string[] };

export interface ParsedEvidence {
  docId?: string;
  quote: string;
  page?: number;
  section?: string;
  chunkIndex?: number;
}

export function extractEdgeEvidence(edge: { evidence_json?: string | null; doc_id?: string | null; properties?: Record<string, unknown> }): ParsedEvidence | null {
  if (edge.evidence_json) {
    try {
      const parsed: unknown = JSON.parse(edge.evidence_json);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const obj = parsed as Record<string, unknown>;
        const quote = typeof obj.quote === 'string' ? obj.quote.trim() : '';
        if (quote) {
          return {
            docId: (typeof obj.doc_id === 'string' && obj.doc_id) || edge.doc_id || undefined,
            quote,
            page: typeof obj.page_no === 'number' ? obj.page_no : undefined,
            section:
              typeof obj.section_title === 'string'
                ? obj.section_title
                : typeof obj.section === 'string'
                  ? obj.section
                  : undefined,
            chunkIndex: typeof obj.chunk_index === 'number' ? obj.chunk_index : undefined,
          };
        }
      } else if (Array.isArray(parsed) && typeof parsed[0] === 'string' && parsed[0].trim()) {
        return { docId: edge.doc_id || undefined, quote: parsed[0].trim() };
      }
    } catch {
      // ignore invalid json
    }
  }
  const propQuote = typeof edge.properties?.evidence_text === 'string' ? edge.properties.evidence_text.trim() : '';
  if (propQuote) {
    return {
      docId: edge.doc_id || undefined,
      quote: propQuote,
      section: typeof edge.properties?.source_name === 'string' ? edge.properties.source_name : undefined,
    };
  }
  return null;
}

export function extractNodeEvidence(node: { evidence_json?: string; doc_id?: string | null }): ParsedEvidence | null {
  if (!node.evidence_json) return null;
  try {
    const parsed: unknown = JSON.parse(node.evidence_json);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const doc = parsed as { mention?: Record<string, unknown>; properties?: Record<string, Record<string, unknown>> };
    const m = doc.mention;
    if (m && typeof m.quote === 'string' && m.quote.trim()) {
      return {
        docId: (typeof m.doc_id === 'string' && m.doc_id) || node.doc_id || undefined,
        quote: m.quote.trim(),
        page: typeof m.page_no === 'number' ? m.page_no : undefined,
        section:
          typeof m.section_title === 'string'
            ? m.section_title
            : typeof m.section === 'string'
              ? m.section
              : undefined,
        chunkIndex: typeof m.chunk_index === 'number' ? m.chunk_index : undefined,
      };
    }
    if (doc.properties) {
      for (const span of Object.values(doc.properties)) {
        if (span && typeof span.quote === 'string' && span.quote.trim()) {
          return {
            docId: (typeof span.doc_id === 'string' && span.doc_id) || node.doc_id || undefined,
            quote: span.quote.trim(),
            page: typeof span.page_no === 'number' ? span.page_no : undefined,
            section:
              typeof span.section_title === 'string'
                ? span.section_title
                : typeof span.section === 'string'
                  ? span.section
                  : undefined,
            chunkIndex: typeof span.chunk_index === 'number' ? span.chunk_index : undefined,
          };
        }
      }
    }
  } catch {
    return null;
  }
  return null;
}

export function formatJudgmentSummary(judgment: Record<string, unknown> | undefined): string {
  if (!judgment || typeof judgment !== 'object') return '待定口径';
  const kind = String(judgment.kind || judgment.type || '').toLowerCase();
  if (kind === 'percentile') {
    const op = String(judgment.operator || '>');
    const p = judgment.percentile ?? judgment.value ?? 99;
    return `${op} 第 ${p} 百分位参考上限`;
  }
  if (kind === 'uln_multiple' || kind === 'multiple') {
    const op = String(judgment.operator || '>=');
    const mult = judgment.multiple ?? judgment.factor ?? judgment.value ?? '';
    return `${op} ${mult} 倍参考上限`;
  }
  if (kind === 'absolute' || kind === 'threshold') {
    const op = String(judgment.operator || '>');
    const val = judgment.value ?? '';
    const unit = judgment.unit ? ` ${judgment.unit}` : '';
    return `${op} ${val}${unit}`.trim();
  }
  if (kind === 'direction' || kind === 'polarity' || judgment.direction || judgment.polarity) {
    const dir = String(judgment.direction || judgment.polarity || judgment.value || '').toUpperCase();
    const map: Record<string, string> = {
      HIGH: '高于参考上限（升高）',
      LOW: '低于参考下限（降低）',
      POS: '阳性 / 存在',
      NEG: '阴性 / 无',
      ABNORMAL: '异常',
    };
    return map[dir] || dir || '方向判定';
  }
  return Object.entries(judgment)
    .filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
    .map(([k, v]) => `${k}=${String(v)}`)
    .slice(0, 3)
    .join(' · ') || '待定口径';
}

export interface SubgraphIndex {
  rootIds: string[];
  rootSet: Set<string>;
  nodeById: Map<string, SubgraphNode>;
  edgeById: Map<string, SubgraphEdge>;
  standardById: Map<string, SubgraphStandard>;
  ruleById: Map<string, SubgraphRule>;
  /** 每个节点在子图里的出向边（父 -> 子） */
  outEdgesByNode: Map<string, SubgraphEdge[]>;
  /** 每个节点在子图里的入向边 */
  inEdgesByNode: Map<string, SubgraphEdge[]>;
  /** 依据节点 -> 挂靠在其依据边上的单项标准 */
  standardsByNodeId: Map<string, SubgraphStandard[]>;
  /** 依据边 -> 单项标准 */
  standardsByEdgeId: Map<string, SubgraphStandard[]>;
  /** 单项标准/依据边 -> 关联的组合规则 */
  rulesByEdgeId: Map<string, SubgraphRule[]>;
  rulesByNodeId: Map<string, SubgraphRule[]>;
  /** 根疾病按临床维度分组的 1-hop 节点（用于初始聚合气泡） */
  dimensionBuckets: {
    key: string;
    meta: DimensionMeta;
    nodeIds: string[];
    pendingCount: number;
    hasDeepChildren: boolean;
  }[];
  /** 统一待审队列（用于右侧快速定位与清零） */
  pendingQueue: {
    key: string;
    kind: 'node' | 'edge' | 'standard' | 'rule';
    id: string;
    title: string;
    subtitle: string;
    badge: string;
    severity: 'error' | 'warn';
    anchorNodeId?: string;
  }[];
}

/** 从子图 API 响应构建高速内存索引（供画布、大纲树、右侧检查栏共用） */
export function buildSubgraphIndex(
  subgraph: DiseaseSubgraphResponse | null,
  extraNodes: SubgraphNode[] = [],
  extraEdges: SubgraphEdge[] = [],
): SubgraphIndex {
  const rootIds = subgraph?.root_ids || [];
  const rootSet = new Set(rootIds);
  const nodeById = new Map<string, SubgraphNode>();
  const edgeById = new Map<string, SubgraphEdge>();
  const standardById = new Map<string, SubgraphStandard>();
  const ruleById = new Map<string, SubgraphRule>();
  const outEdgesByNode = new Map<string, SubgraphEdge[]>();
  const inEdgesByNode = new Map<string, SubgraphEdge[]>();
  const standardsByNodeId = new Map<string, SubgraphStandard[]>();
  const standardsByEdgeId = new Map<string, SubgraphStandard[]>();
  const rulesByEdgeId = new Map<string, SubgraphRule[]>();
  const rulesByNodeId = new Map<string, SubgraphRule[]>();

  for (const n of subgraph?.nodes || []) nodeById.set(n.id, n);
  for (const n of extraNodes) {
    if (!nodeById.has(n.id)) nodeById.set(n.id, n);
  }

  for (const e of [...(subgraph?.edges || []), ...extraEdges]) {
    if (edgeById.has(e.id)) continue;
    if (!nodeById.has(e.source) || !nodeById.has(e.target)) continue;
    edgeById.set(e.id, e);
    const out = outEdgesByNode.get(e.source) || [];
    out.push(e);
    outEdgesByNode.set(e.source, out);
    const inn = inEdgesByNode.get(e.target) || [];
    inn.push(e);
    inEdgesByNode.set(e.target, inn);
  }

  for (const st of subgraph?.standards || []) {
    standardById.set(st.id, st);
    if (st.edge_id) {
      const list = standardsByEdgeId.get(st.edge_id) || [];
      list.push(st);
      standardsByEdgeId.set(st.edge_id, list);
      const edge = edgeById.get(st.edge_id);
      if (edge) {
        const basisNodeId = rootSet.has(edge.source) ? edge.target : edge.source;
        const nList = standardsByNodeId.get(basisNodeId) || [];
        if (!nList.some((x) => x.id === st.id)) {
          nList.push(st);
          standardsByNodeId.set(basisNodeId, nList);
        }
      }
    }
  }

  for (const rl of subgraph?.rules || []) {
    ruleById.set(rl.id, rl);
    const linkedNodeIds = new Set<string>();
    for (const eid of rl.source_edge_ids || []) {
      const eList = rulesByEdgeId.get(eid) || [];
      if (!eList.some((x) => x.id === rl.id)) {
        eList.push(rl);
        rulesByEdgeId.set(eid, eList);
      }
      const edge = edgeById.get(eid);
      if (edge) {
        linkedNodeIds.add(rootSet.has(edge.source) ? edge.target : edge.source);
      }
    }
    for (const nid of linkedNodeIds) {
      const nList = rulesByNodeId.get(nid) || [];
      if (!nList.some((x) => x.id === rl.id)) {
        nList.push(rl);
        rulesByNodeId.set(nid, nList);
      }
    }
  }

  // 根疾病 1-hop 节点按临床维度归桶
  const hop1Ids = new Set<string>();
  for (const rid of rootIds) {
    for (const e of outEdgesByNode.get(rid) || []) {
      if (!rootSet.has(e.target)) hop1Ids.add(e.target);
    }
    for (const e of inEdgesByNode.get(rid) || []) {
      if (!rootSet.has(e.source)) hop1Ids.add(e.source);
    }
  }

  const bucketMap = new Map<string, string[]>();
  for (const nid of hop1Ids) {
    const n = nodeById.get(nid);
    if (!n) continue;
    const dim = getDimensionKey(n.label);
    const arr = bucketMap.get(dim) || [];
    arr.push(nid);
    bucketMap.set(dim, arr);
  }

  // 计算某 1-hop 节点及其下游子树是否有待审项
  const subtreeHasPending = (startId: string): number => {
    const visited = new Set<string>();
    const queue = [startId];
    let pending = 0;
    while (queue.length > 0) {
      const cur = queue.shift()!;
      if (visited.has(cur)) continue;
      visited.add(cur);
      const node = nodeById.get(cur);
      if (node?.has_hard_issue) pending += 1;
      for (const st of standardsByNodeId.get(cur) || []) {
        if (st.status === 'pending' || st.status === 'stale') pending += 1;
      }
      for (const rl of rulesByNodeId.get(cur) || []) {
        if (rl.status === 'pending' || rl.status === 'stale') pending += 1;
      }
      for (const e of outEdgesByNode.get(cur) || []) {
        if (e.has_issue) pending += 1;
        if (!rootSet.has(e.target) && !visited.has(e.target)) {
          queue.push(e.target);
        }
      }
    }
    return pending;
  };

  const dimensionBuckets = DIMENSION_CONFIG.map((meta) => {
    const nodeIds = (bucketMap.get(meta.key) || []).sort((a, b) => {
      const na = nodeById.get(a);
      const nb = nodeById.get(b);
      if ((na?.has_hard_issue ? 0 : 1) !== (nb?.has_hard_issue ? 0 : 1)) {
        return na?.has_hard_issue ? -1 : 1;
      }
      const ca = (outEdgesByNode.get(a)?.length || 0) + (standardsByNodeId.get(a)?.length || 0);
      const cb = (outEdgesByNode.get(b)?.length || 0) + (standardsByNodeId.get(b)?.length || 0);
      if (ca !== cb) return cb - ca;
      return (na?.name || '').localeCompare(nb?.name || '', 'zh-CN');
    });

    // 同时计入根疾病到该组节点的 1-hop 待审边
    let pendingCount = 0;
    const countedEdges = new Set<string>();
    for (const nid of nodeIds) {
      pendingCount += subtreeHasPending(nid);
      for (const e of inEdgesByNode.get(nid) || []) {
        if (rootSet.has(e.source) && e.has_issue && !countedEdges.has(e.id)) {
          countedEdges.add(e.id);
          pendingCount += 1;
        }
      }
    }
    const hasDeepChildren = nodeIds.some(
      (nid) =>
        (outEdgesByNode.get(nid)?.length || 0) > 0 ||
        (standardsByNodeId.get(nid)?.length || 0) > 0,
    );
    return { key: meta.key, meta, nodeIds, pendingCount, hasDeepChildren };
  }).filter((b) => b.nodeIds.length > 0);

  // 构建统一待审队列
  const pendingQueue: SubgraphIndex['pendingQueue'] = [];
  for (const n of nodeById.values()) {
    if (!n.has_hard_issue) continue;
    const isCodeMissing =
      n.hard_issue_flags.includes('basis_no_dict_code') ||
      n.hard_issue_flags.includes('dict_conflict');
    pendingQueue.push({
      key: `node:${n.id}`,
      kind: 'node',
      id: n.id,
      title: n.name,
      subtitle: `${getNodeVisual(n.label).shortName}${n.depth >= 2 ? ` · ${n.depth}跳` : ''}`,
      badge: n.conflict_count > 0 ? `差异 ${n.conflict_count}` : isCodeMissing ? '缺字典码' : '待确认',
      severity: isCodeMissing ? 'error' : 'warn',
      anchorNodeId: n.id,
    });
  }
  for (const e of edgeById.values()) {
    if (!e.has_issue) continue;
    const src = nodeById.get(e.source);
    const dst = nodeById.get(e.target);
    pendingQueue.push({
      key: `edge:${e.id}`,
      kind: 'edge',
      id: e.id,
      title: `${src?.name || e.start_node_name || ''} → ${dst?.name || e.end_node_name || ''}`,
      subtitle: e.relation_display_name,
      badge: e.status === 'pending' ? '关系待审' : '需核对',
      severity: e.issue_flags.includes('basis_endpoint_no_code') ? 'error' : 'warn',
      anchorNodeId: rootSet.has(e.source) ? e.target : e.source,
    });
  }
  for (const st of standardById.values()) {
    if (st.status !== 'pending' && st.status !== 'stale') continue;
    const edge = st.edge_id ? edgeById.get(st.edge_id) : undefined;
    const anchor = edge ? (rootSet.has(edge.source) ? edge.target : edge.source) : rootIds[0];
    pendingQueue.push({
      key: `standard:${st.id}`,
      kind: 'standard',
      id: st.id,
      title: st.item_name,
      subtitle: `单项标准 · ${formatJudgmentSummary(st.judgment)}`,
      badge: st.status === 'stale' ? '待重审' : '待审核',
      severity: 'warn',
      anchorNodeId: anchor,
    });
  }
  for (const rl of ruleById.values()) {
    if (rl.status !== 'pending' && rl.status !== 'stale') continue;
    const firstEdge = (rl.source_edge_ids || []).map((id) => edgeById.get(id)).find(Boolean);
    const anchor = firstEdge ? (rootSet.has(firstEdge.source) ? firstEdge.target : firstEdge.source) : rootIds[0];
    pendingQueue.push({
      key: `rule:${rl.id}`,
      kind: 'rule',
      id: rl.id,
      title: rl.llm_reason?.slice(0, 32) || `${rl.disease_name || ''}组合规则`,
      subtitle: `组合规则 · ${rl.rule_type}`,
      badge: rl.status === 'stale' ? '待重审' : '待审核',
      severity: 'warn',
      anchorNodeId: anchor,
    });
  }

  return {
    rootIds,
    rootSet,
    nodeById,
    edgeById,
    standardById,
    ruleById,
    outEdgesByNode,
    inEdgesByNode,
    standardsByNodeId,
    standardsByEdgeId,
    rulesByEdgeId,
    rulesByNodeId,
    dimensionBuckets,
    pendingQueue,
  };
}

/** 计算从任意根疾病到达目标节点的最短路径节点 ID 列表（用于点击待审项或搜索时自动逐层展开） */
export function findPathFromRoots(index: SubgraphIndex, targetNodeId: string): string[] {
  if (index.rootSet.has(targetNodeId)) return [targetNodeId];
  const prev = new Map<string, string | null>();
  const queue: string[] = [];
  for (const rid of index.rootIds) {
    prev.set(rid, null);
    queue.push(rid);
  }
  while (queue.length > 0) {
    const cur = queue.shift()!;
    if (cur === targetNodeId) break;
    for (const e of index.outEdgesByNode.get(cur) || []) {
      if (!prev.has(e.target)) {
        prev.set(e.target, cur);
        queue.push(e.target);
      }
    }
    if (index.rootSet.has(cur)) {
      for (const e of index.inEdgesByNode.get(cur) || []) {
        if (!prev.has(e.source)) {
          prev.set(e.source, cur);
          queue.push(e.source);
        }
      }
    }
  }
  if (!prev.has(targetNodeId)) return [];
  const path: string[] = [];
  let p: string | null | undefined = targetNodeId;
  while (p) {
    path.push(p);
    p = prev.get(p);
  }
  return path.reverse();
}

/** 节点在子图内的可展开下级总数（子节点 + 挂靠标准/规则） */
export function countExpandableChildren(index: SubgraphIndex, nodeId: string): number {
  const childIds = new Set<string>();
  for (const e of index.outEdgesByNode.get(nodeId) || []) {
    if (e.target !== nodeId && !index.rootSet.has(e.target)) {
      childIds.add(e.target);
    }
  }
  const stdCount = (index.standardsByNodeId.get(nodeId) || []).length;
  const ruleCount = (index.rulesByNodeId.get(nodeId) || []).length;
  return childIds.size + stdCount + ruleCount;
}
