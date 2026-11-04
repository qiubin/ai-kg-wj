import {
  CheckOutlined,
  CloseOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  FileTextOutlined,
  NodeIndexOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SaveOutlined,
  SearchOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Tabs,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  approveGraph,
  createKgRelationship,
  deleteKgNode,
  deleteKgRelationship,
  getGeneratedKnowledge,
  listKnowledgeTemplates,
  mergeGraphNodes,
  rejectGraph,
  syncGraphToBusiness,
  updateKgNode,
  updateKgRelationship,
  GraphSyncResult,
  KnowledgeTemplate,
} from '../../api/knowledge';
import { getChunks, listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';


/** 合并交互消费的节点行最小形状（表格行来自宽松列表，按此断言）。 */
interface MergeNodeRow {
  id: string;
  name: string;
  label: string;
  status?: string;
}

/** 从 axios/Error 里取出可读消息（外部输入，逐层取窄类型）。 */
function errorText(err: unknown): string {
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

const PALETTE = [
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

const DEFAULT_LABEL_MAP: Record<string, string> = {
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

const getCatColor = (cat: string) => {
  if (!cat) return PALETTE[0];
  let hash = 0;
  for (let i = 0; i < cat.length; i++) hash = cat.charCodeAt(i) + ((hash << 5) - hash);
  return PALETTE[Math.abs(hash) % PALETTE.length];
};

const formatTime = (v?: string) => (v ? String(v).replace('T', ' ').slice(0, 19) : '—');

// 质量标记 -> 可读文案（L1 自动门禁产出的可疑原因）
const GRAPH_QUALITY_FLAG_LABELS: Record<string, string> = {
  props_empty: '模板声明属性全部为空',
  low_fill: '属性填充率过低',
  label_not_in_template: '实体类别不在图谱模板声明中',
  unknown_type: '实体类别不在图谱模板声明中',
  isolated_disease_node: '孤立疾病实体（无图谱关联关系）',
};

/** 审核优先级：数值越小越可疑（与后端 list_generated 的排序口径一致）。 */
function riskRank(row: { quality_flags?: unknown }): number {
  const raw = typeof row.quality_flags === 'string'
    ? row.quality_flags
    : JSON.stringify(row.quality_flags ?? []);
  if (raw.includes('unknown_type') || raw.includes('label_not_in_template')) return 0;
  if (raw.includes('props_empty')) return 1;
  if (raw.includes('isolated_disease_node')) return 2;
  return 3;
}

function CatPill({ value, labelMap }: { value: string; labelMap?: Record<string, string> }) {
  const displayText = labelMap?.[value] || DEFAULT_LABEL_MAP[value] || value;
  const c = getCatColor(value);
  return (
    <span style={{ padding: '2px 10px', borderRadius: 99, fontSize: 12, fontWeight: 600, background: c.bg, color: c.text, border: `1px solid ${c.border}` }}>
      {displayText}
    </span>
  );
}

export function GraphData() {
  // Graph nodes & relationships
  const [nodes, setNodes] = useState<any[]>([]);
  const [relations, setRelations] = useState<any[]>([]);
  const [pendingNodes, setPendingNodes] = useState<any[]>([]);
  const [pendingRelations, setPendingRelations] = useState<any[]>([]);

  // Documents & Graph Templates
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [loading, setLoading] = useState(false);

  // Edit / Review Drawer
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedNode, setSelectedNode] = useState<any>(null);
  const [savingDrawer, setSavingDrawer] = useState(false);
  const [editingRelId, setEditingRelId] = useState<string | null>(null);
  const [editingRelName, setEditingRelName] = useState<string>('');
  const [mergeCandidates, setMergeCandidates] = useState<MergeNodeRow[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState<string>('');
  const [mergeAlsoSynonym, setMergeAlsoSynonym] = useState(true);
  const [merging, setMerging] = useState(false);
  // 溯源原文查看（RAG 式）：doc chunks + 当前证据 chunk 前后文 + 引句高亮
  const [sourceView, setSourceView] = useState<{
    open: boolean;
    loading: boolean;
    docId: string;
    chunkIndex?: number;
    quote: string;
    page?: number;
    section?: string;
    context: { chunk_index: number; content: string; page_no?: number | null; section_title?: string | null }[];
  }>({ open: false, loading: false, docId: '', quote: '', context: [] });

  const openSourceView = async (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => {
    setSourceView({ open: true, loading: true, docId, chunkIndex, quote, page, section, context: [] });
    try {
      const allChunks = await getChunks(docId);
      const idx = allChunks.findIndex(c => c.chunk_index === chunkIndex);
      // 命中 chunk 居中，前后各 1 个作上下文；找不到（chunk 已重建或存量
      // mention 无 chunk_index）就按首个内容包含引句的 chunk 兜底，并把
      // 实际锚点回写 chunkIndex，让 Modal 的锚点样式与高亮正常生效。
      const norm = (s: string) => s.replace(/\s+/g, '');
      const probe = quote ? norm(quote).slice(0, 30) : '';
      const anchor = idx >= 0 ? idx : allChunks.findIndex(c => probe && norm(c.content).includes(probe));
      const effective = anchor >= 0 ? allChunks[anchor].chunk_index : undefined;
      let start = Math.max(0, (anchor >= 0 ? anchor : 0) - 2);
      let end = Math.min(allChunks.length, (anchor >= 0 ? anchor : 0) + 3);
      if (anchor >= 0) {
        const anchorSection = allChunks[anchor].section_title;
        let s = anchor;
        while (s > 0 && allChunks[s - 1].section_title === anchorSection && (anchor - (s - 1)) < 4) s -= 1;
        let e = anchor;
        while (e + 1 < allChunks.length && allChunks[e + 1].section_title === anchorSection && ((e + 1) - anchor) < 3) e += 1;
        start = Math.max(0, Math.min(start, s));
        end = Math.min(allChunks.length, Math.max(end, e + 1));
      }
      setSourceView(prev => ({ ...prev, loading: false, chunkIndex: effective, context: allChunks.slice(start, end).map(c => ({
        chunk_index: c.chunk_index, content: c.content, page_no: c.page_no, section_title: c.section_title,
      })) }));
    } catch {
      setSourceView(prev => ({ ...prev, loading: false, context: [] }));
    }
  };
  const [drawerForm] = Form.useForm();
  const [newRelForm] = Form.useForm();

  // Selection
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);

  // Filter conditions: 疾病类是图谱的主实体与审核入口，默认只看疾病，
  // 清空类型即回到全部类别。
  const DEFAULT_FILTERS = { keyword: '', nodeType: 'Disease' as string | undefined, status: 'all', docId: undefined as string | undefined };
  const [inputValues, setInputValues] = useState(DEFAULT_FILTERS);
  const [queryFilters, setQueryFilters] = useState(DEFAULT_FILTERS);

  // Sync state
  const [bizSyncing, setBizSyncing] = useState(false);
  const [bizSyncResult, setBizSyncResult] = useState<GraphSyncResult | null>(null);
  const [syncStats, setSyncStats] = useState<{ synced_nodes_count?: number; synced_relationships_count?: number }>({});
  const [reviewing, setReviewing] = useState(false);

  async function fetchData() {
    setLoading(true);
    try {
      const [generated, docList, tpls] = await Promise.all([
        getGeneratedKnowledge(),
        listDocuments(),
        listKnowledgeTemplates('graph'),
      ]);
      setNodes(generated.kg_nodes || []);
      setRelations(generated.kg_relationships || []);
      setPendingNodes(generated.kg_pending_nodes || []);
      setPendingRelations(generated.kg_pending_relationships || []);
      setDocs(docList);
      setTemplates(tpls);
      setSyncStats(generated.sync_stats || {});
    } catch {
      message.error('加载图谱数据失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { fetchData(); }, []);

  const docMap = useMemo(() => Object.fromEntries(docs.map(d => [d.id, d])), [docs]);

  // All node instances deduped by id.
  // 排序：疾病类置前（图谱以疾病为主实体，审核从疾病切入），类内保持
  // 后端审核优先级口径（可疑项优先，同级时间倒序）。
  const allNodes = useMemo(() => {
    const map = new Map<string, any>();
    [...pendingNodes, ...nodes].forEach(n => { if (n?.id) map.set(n.id, n); });
    return [...map.values()].sort((a, b) => {
      const diseaseFirst = (String(a?.label || '').toLowerCase() === 'disease' ? 0 : 1)
        - (String(b?.label || '').toLowerCase() === 'disease' ? 0 : 1);
      if (diseaseFirst !== 0) return diseaseFirst;
      const risk = riskRank(a) - riskRank(b);
      if (risk !== 0) return risk;
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    });
  }, [pendingNodes, nodes]);

  // Translation map for category labels (template classes + default dictionary)
  const labelToNameMap = useMemo(() => {
    const map: Record<string, string> = { ...DEFAULT_LABEL_MAP };
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const code = nc.classCode || nc.class_code || nc.code || nc.label;
          const name = nc.className || nc.class_name || nc.name;
          if (code && name) {
            map[code] = name;
          }
        });
      }
    });
    return map;
  }, [templates]);

  // Node type options extracted from graph templates + actual data labels
  const nodeTypeOptions = useMemo(() => {
    const typeMap = new Map<string, string>();
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const code = nc.classCode || nc.class_code || nc.code || nc.label;
          const name = nc.className || nc.class_name || nc.name;
          if (code) {
            typeMap.set(code, name || labelToNameMap[code] || code);
          }
        });
      }
    });
    // Add existing labels from dataset
    allNodes.forEach(n => {
      if (n.label && !typeMap.has(n.label)) {
        typeMap.set(n.label, labelToNameMap[n.label] || n.label);
      }
    });
    return Array.from(typeMap.entries()).map(([val, lbl]) => ({
      value: val,
      label: lbl,
    }));
  }, [templates, allNodes, labelToNameMap]);

  // Expected properties mapped by class label / code from graph templates
  const expectedPropsMap = useMemo(() => {
    const map: Record<string, string[]> = {};
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const code = nc.classCode || nc.class_code || nc.code || nc.label;
          if (code) {
            const props = (nc.properties || []).map((p: any) => p.code || p.id || p.name).filter(Boolean);
            map[code] = props;
            if (nc.className) map[nc.className] = props;
            if (nc.name) map[nc.name] = props;
          }
        });
      }
    });
    return map;
  }, [templates]);

  // Combined relations map by node name (legacy: display-only fallbacks)
  const relationsByNodeName = useMemo(() => {
    const map: Record<string, any[]> = {};
    [...pendingRelations, ...relations].forEach((r: any) => {
      (map[r.start_node_name] ||= []).push({ ...r, direction: 'outbound', target: r.end_node_name });
      (map[r.end_node_name] ||= []).push({ ...r, direction: 'inbound', target: r.start_node_name });
    });
    return map;
  }, [pendingRelations, relations]);

  // Relations indexed by node ID: the source of truth for the review drawer.
  // 同名异类节点（如「头痛」同时存在 Symptom 与 Alias 两个实例）按名字索引
  // 会拿错端点类别，关系表端点存的是节点 id，按 id 匹配才是正确语义。
  const relationsByNodeId = useMemo(() => {
    const map: Record<string, any[]> = {};
    [...pendingRelations, ...relations].forEach((r: any) => {
      (map[r.start_node_id] ||= []).push({ ...r, direction: 'outbound' });
      (map[r.end_node_id] ||= []).push({ ...r, direction: 'inbound' });
    });
    return map;
  }, [pendingRelations, relations]);

  // 质量分单一事实来源：后端 _graph_node_quality 落库时算好的存储分
  // （0~1，与 status/flags 同源同阈值）。展示/排序/均值全部读它，不再
  // 前端重算——旧重算系数与后端不一致（同一节点后端 0.5、界面 40%），
  // 且列默认值 1.0 需在缺失时兜底。
  const storedScore = (node: { quality_score?: number } | null | undefined) =>
    Math.round((typeof node?.quality_score === 'number' ? node.quality_score : 1) * 100);

  const avgNodeCoverage = useMemo(() => {
    if (allNodes.length === 0) return 100;
    const sum = allNodes.reduce((acc, n) => acc + storedScore(n), 0);
    return Math.round(sum / allNodes.length);
  }, [allNodes]);

  const filteredAllNodes = useMemo(() => {
    return allNodes.filter(n => {
      if (queryFilters.status === 'synced' && !n.is_synced) return false;
      if (queryFilters.status === 'unsynced' && n.is_synced) return false;
      if (queryFilters.status === 'pending' && n.status !== 'pending') return false;
      // 源文档精确筛选：与关键字、类型是 AND 关系，用于定位某篇文档的某类实体。
      if (queryFilters.docId && n.doc_id !== queryFilters.docId) return false;
      if (queryFilters.keyword) {
        // 定位实体用：只匹配节点名称；文档维度交给左侧「源文档」下拉，
        // 避免同一个输入框同时承担两种语义。
        const kw = queryFilters.keyword.toLowerCase();
        if (!(n.name || '').toLowerCase().includes(kw)) return false;
      }
      if (queryFilters.nodeType) {
        if ((n.label || '').toLowerCase() !== queryFilters.nodeType.toLowerCase()) return false;
      }
      return true;
    });
  }, [allNodes, queryFilters]);

  // Open Drawer to review/edit any node
  const openNodeDrawer = (record: {
    name?: string;
    label?: string;
    code?: string;
    dict_term_code?: string;
    properties?: Record<string, unknown>;
  }) => {
    setSelectedNode(record);
    const propsList = Object.entries(record.properties || {}).map(([key, value]) => ({ key, value: String(value) }));
    drawerForm.setFieldsValue({
      name: record.name || '',
      label: record.label || '',
      // 编码回填：字典标准编码（Oracle AC 匹配）优先，手工 code 兜底。
      code: String(record.dict_term_code || '').trim() || record.code || '',
      properties: propsList,
    });
    newRelForm.resetFields();
    setEditingRelId(null);
    setDrawerOpen(true);
  };

  // Single "保存" action
  const handleSaveOnly = async () => {
    if (!selectedNode) return;
    try {
      setSavingDrawer(true);
      const values = await drawerForm.validateFields();
      const propsMap: Record<string, string> = {};
      (values.properties || []).forEach((p: any) => {
        if (p && p.key && p.key.trim()) {
          propsMap[p.key.trim()] = p.value || '';
        }
      });

      await updateKgNode(selectedNode.id, {
        name: values.name,
        label: values.label,
        code: values.code,
        properties: propsMap,
      });

      message.success('保存成功');
      setDrawerOpen(false);
      await fetchData();
    } catch (err: any) {
      message.error(`保存失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setSavingDrawer(false);
    }
  };

  // Add relationship from drawer
  const handleAddRelationship = async () => {
    if (!selectedNode) return;
    try {
      const vals = await newRelForm.validateFields();
      const targetNode = allNodes.find(n => n.id === vals.target_node_id);
      if (!targetNode) {
        message.warning('请选择目标节点');
        return;
      }
      const isOutbound = vals.direction === 'outbound';
      await createKgRelationship({
        doc_id: selectedNode.doc_id,
        start_node_id: isOutbound ? selectedNode.id : targetNode.id,
        start_node_name: isOutbound ? selectedNode.name : targetNode.name,
        end_node_id: isOutbound ? targetNode.id : selectedNode.id,
        end_node_name: isOutbound ? targetNode.name : selectedNode.name,
        relation_type: vals.relation_name || 'RELATED_TO',
        relation_name: vals.relation_name || '关联',
        status: 'active',
      });
      message.success('已添加关联关系');
      newRelForm.resetFields();
      await fetchData();
    } catch (err: any) {
      message.error(`添加关系失败：${err?.message || err}`);
    }
  };

  // Edit relationship name
  const handleUpdateRelationship = async (relId: string, newName: string) => {
    if (!newName.trim()) {
      message.warning('关系名称不能为空');
      return;
    }
    try {
      await updateKgRelationship(relId, { relation_name: newName.trim(), relation_type: newName.trim() });
      message.success('关联关系已更新');
      setEditingRelId(null);
      await fetchData();
    } catch (err: any) {
      message.error(`更新关系失败：${err?.message || err}`);
    }
  };

  // ── 人工审核：pending -> active（通过）/ 删除（驳回）──
  // 资产库是审核工作台：抽取结果先进待审核，人工确认后再同步业务库
  // （sync-business/graph 只推 status='active'，所以审核是同步的前置动作）。
  const pendingSelectedIds = useMemo(
    () => allNodes.filter(n => selectedRowKeys.includes(n.id) && n.status === 'pending').map(n => n.id),
    [allNodes, selectedRowKeys],
  );

  const runReview = async (approve: boolean) => {
    const targets = allNodes.filter(n => selectedRowKeys.includes(n.id) && n.status === 'pending');
    if (!targets.length) {
      message.warning('请先勾选「待审核」状态的节点');
      return;
    }
    const byDoc = new Map<string, string[]>();
    targets.forEach(n => {
      const docId = String(n.doc_id || '');
      byDoc.set(docId, [...(byDoc.get(docId) || []), String(n.id)]);
    });
    setReviewing(true);
    const key = 'kg_review';
    message.loading({ content: approve ? '正在通过审核…' : '正在驳回…', key, duration: 0 });
    let ok = 0;
    try {
      for (const [docId, ids] of byDoc) {
        const res = approve ? await approveGraph(docId, ids) : await rejectGraph(docId, ids);
        ok += Number((approve ? res?.approved_nodes : res?.deleted_nodes) ?? 0);
      }
      message.destroy(key);
      message.success(approve ? `已通过 ${ok} 个节点（可同步业务库）` : `已驳回 ${ok} 个节点`);
      setSelectedRowKeys([]);
      await fetchData();
    } catch (err: unknown) {
      message.destroy(key);
      message.error(`${approve ? '审核通过' : '驳回'}失败：${errorText(err)}`);
    } finally {
      setReviewing(false);
    }
  };

  // Sync execution
  const executeSync = async (nodeIds?: string[]) => {
    setBizSyncing(true);
    try {
      message.loading({ content: '正在同步图谱节点实例及关联数据到业务库…', key: 'kg_biz_sync', duration: 0 });
      const res = await syncGraphToBusiness(nodeIds ? { node_ids: nodeIds } : {});
      setBizSyncResult(res);
      message.destroy('kg_biz_sync');
      message.success(`图谱同步完成：节点新增 ${res.inserted_nodes} / 更新 ${res.updated_nodes}，关系新增 ${res.inserted_relationships} / 更新 ${res.updated_relationships}`);
      setSelectedRowKeys([]);
      await fetchData();
    } catch (err: any) {
      message.destroy('kg_biz_sync');
      message.error(`同步失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setBizSyncing(false);
    }
  };

  // Toolbar "同步" button handler
  const handleToolbarSync = () => {
    if (selectedRowKeys.length > 0) {
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【批量同步】确认同步勾选图谱节点？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <p>您已勾选 <b>{selectedRowKeys.length}</b> 个图谱节点。</p>
            <p style={{ color: '#64748B', fontSize: 13 }}>将同步所选节点及其关联关系与端点节点写入业务库（<code>zycdss.neo4j_node / neo4j_relationship</code>）。</p>
          </div>
        ),
        okText: `确认同步 (${selectedRowKeys.length} 项)`,
        cancelText: '取消',
        okButtonProps: { style: { background: '#0E7490' } },
        onOk: () => executeSync(selectedRowKeys as string[]),
      });
    } else if (filteredAllNodes.length < allNodes.length && filteredAllNodes.length > 0) {
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【条件筛选同步】确认同步当前筛选图谱节点？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <p>当前未勾选特定节点，将同步当前筛选匹配的 <b>{filteredAllNodes.length}</b> 个节点及其关联数据。</p>
            <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.neo4j_node / zycdss.neo4j_relationship</code></p>
          </div>
        ),
        okText: `确认同步筛选 (${filteredAllNodes.length} 项)`,
        cancelText: '取消',
        okButtonProps: { style: { background: '#0E7490' } },
        onOk: () => executeSync(filteredAllNodes.map(x => x.id)),
      });
    } else {
      if (allNodes.length === 0) {
        message.warning('当前暂无图谱节点可供同步');
        return;
      }
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#D97706' }} /><span>【全量同步提醒】确定全量同步所有图谱数据？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#D97706' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <Alert
              type="warning"
              showIcon
              message="注意：您正在触发图谱全量同步"
              description={`本次将全量同步全部 ${allNodes.length} 个节点及图谱关系到业务库。按 标签+名称 幂等写入与更新。`}
              style={{ marginBottom: 12 }}
            />
            <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.neo4j_node / zycdss.neo4j_relationship</code></p>
          </div>
        ),
        okText: `确认执行全量同步 (${allNodes.length} 个节点)`,
        cancelText: '取消',
        okButtonProps: { danger: true },
        onOk: () => executeSync(),
      });
    }
  };

  /** 工具栏"合并"入口：勾选 ≥2 个同类型节点后打开，从勾选集取候选。 */
  const openMergeModal = () => {
    const picked = (allNodes as MergeNodeRow[]).filter(n => selectedRowKeys.includes(n.id));
    const labels = new Set(picked.map(n => n.label));
    if (picked.length < 2) {
      message.warning('请先勾选至少 2 个要合并的节点');
      return;
    }
    if (labels.size > 1) {
      message.warning('只能合并同类型节点（当前勾选包含多种类型）');
      return;
    }
    setMergeCandidates(picked);
    setMergeTargetId('');
    setMergeAlsoSynonym(true);
  };

  const handleMergeNodes = async () => {
    const sources = mergeCandidates.filter(n => n.id !== mergeTargetId);
    if (!mergeTargetId || sources.length === 0) return;
    setMerging(true);
    let ok = 0;
    let migrated = 0;
    let synonymAdded = false;
    try {
      for (const src of sources) {
        const res = await mergeGraphNodes(src.id, mergeTargetId, mergeAlsoSynonym);
        ok += 1;
        migrated += res.migrated_relationships;
        synonymAdded = synonymAdded || res.dict_synonym_added;
      }
      message.success(`已合并 ${ok} 个节点（迁移关系 ${migrated} 条${synonymAdded ? '，同义词已记入字典' : ''}）`);
      const mergedIds = new Set(sources.map(s => s.id));
      setMergeCandidates([]);
      setSelectedRowKeys(prev => prev.filter(k => !mergedIds.has(String(k))));
      await fetchData();
    } catch (err: unknown) {
      message.error(`合并失败（已完成 ${ok}/${sources.length}）：${errorText(err)}`);
      await fetchData();
    } finally {
      setMerging(false);
    }
  };

  const handleDeleteNode = async (node: any) => {
    try {
      const result = await deleteKgNode(node.id);
      message.success(`节点 [${node.name}] 已删除（清理 ${result.deleted_kg_relationships} 条关联关系）`);
      setSelectedRowKeys(prev => prev.filter(k => k !== node.id));
      await fetchData();
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  };

  const handleDeleteRelationship = async (rel: any) => {
    try {
      await deleteKgRelationship(rel.id);
      message.success('关系已删除');
      await fetchData();
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  };

  const columns = [
    {
      title: '同步状态',
      width: 100,
      render: (_: any, r: any) => (
        r.status === 'pending' ? (
          <Tooltip title="待人工审核：通过后才会进入同步队列">
            <Tag color="warning" bordered={false} style={{ borderRadius: 99 }}>待审核</Tag>
          </Tooltip>
        ) : r.is_synced ? (
          <Tag color="blue" bordered={false} style={{ borderRadius: 99 }}>已同步</Tag>
        ) : (
          <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未同步</Tag>
        )
      ),
    },
    {
      title: '实体名称',
      dataIndex: 'name',
      width: 170,
      ellipsis: true,
      render: (v: string) => <Typography.Text strong style={{ fontSize: 14 }}>{v}</Typography.Text>,
    },
    {
      title: '编号',
      width: 140,
      ellipsis: true,
      render: (_: unknown, row: unknown) => {
        // 字典标准编码（Oracle 字典 AC 匹配）优先；模板属性 code/icd10 兜底。
        const r = row as {
          dict_term_code?: string;
          dict_name?: string;
          dict_code?: string;
          properties?: Record<string, unknown>;
        };
        const propStr = (key: string): string => {
          const v = r.properties?.[key];
          return typeof v === 'string' ? v.trim() : '';
        };
        const dictCode = typeof r.dict_term_code === 'string' ? r.dict_term_code.trim() : '';
        const code = dictCode || propStr('code') || propStr('icd10');
        if (!code) {
          return <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>;
        }
        const fromDict = Boolean(dictCode);
        return (
          <Tooltip
            title={
              fromDict
                ? `字典标准编码（${r.dict_name || r.dict_code || '标准字典'}）`
                : '模板属性编码（未经字典校验）'
            }
          >
            <Tag
              bordered={false}
              style={{
                borderRadius: 6,
                fontFamily: 'monospace',
                fontSize: 12,
                color: fromDict ? '#0E7490' : '#64748B',
                background: fromDict ? '#ECFEFF' : '#F1F5F9',
                border: `1px solid ${fromDict ? '#A5F3FC' : '#E2E8F0'}`,
                maxWidth: '100%',
              }}
            >
              {code}
            </Tag>
          </Tooltip>
        );
      },
    },
    {
      title: '类别',
      dataIndex: 'label',
      width: 120,
      render: (v: string) => <CatPill value={v || ''} labelMap={labelToNameMap} />,
    },
    {
      title: (
        <Tooltip title={<div style={{ fontSize: 12, lineHeight: 1.8 }}><div><b>溯源：这些信息是从原文哪里抄来的？</b></div><div>系统把每个属性值拿回原文逐字找——<b>找得到</b> = 照抄原文某句话；<b>找不到</b> = AI 整理归纳的（多数是正常的规范化改写，也可能有错），机器分不出哪种，标出来请人把关。</div><div>「证据 x/y」= y 个已填属性中 x 个能在原文找到原句。绿 = 照抄原文；黄/红 = 整理归纳的多，建议抽查。</div></div>}>
          <span>溯源 ℹ️</span>
        </Tooltip>
      ),
      width: 130,
      render: (_: unknown, r: { evidence_json?: string; properties?: Record<string, unknown>; doc_id: string }) => {
        // 属性证据覆盖：已对齐属性数 / 已填充属性数。无属性且无实体
        // 出处显示 —；有属性显示「证据 x/y」胶囊；点击跳实体出处原文。
        let evDoc: { mention?: { quote?: string; page_no?: number; section?: string; chunk_index?: number }; properties?: Record<string, unknown> } = {};
        try {
          const parsed: unknown = JSON.parse(r.evidence_json || '');
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            evDoc = parsed as typeof evDoc;
          }
        } catch { evDoc = {}; }
        const filled = Object.values(r.properties || {}).filter(v => String(v ?? '').trim()).length;
        const grounded = evDoc.properties ? Object.keys(evDoc.properties).length : 0;
        const mention = evDoc.mention;
        const mentionQuote = typeof mention?.quote === 'string' ? mention.quote : '';
        const hasMention = mentionQuote.trim().length > 0;
        if (filled === 0) {
          return hasMention ? (
            <Tooltip title={<div style={{ fontSize: 12 }}>无属性，仅实体出处；点击查看原文<div style={{ opacity: 0.7, marginTop: 2 }}>{mentionQuote.slice(0, 40)}</div></div>}>
              <span
                role="button"
                tabIndex={0}
                style={{ cursor: 'pointer' }}
                onClick={() => openSourceView(
                  r.doc_id,
                  typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                  mentionQuote,
                  typeof mention?.page_no === 'number' ? mention.page_no : undefined,
                  typeof mention?.section === 'string' ? mention.section : undefined,
                )}
              >
                <FileTextOutlined style={{ color: '#0E7490', fontSize: 14 }} />
              </span>
            </Tooltip>
          ) : <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>;
        }
        const ratio = grounded / filled;
        const color = ratio >= 0.99 ? '#10B981' : ratio >= 0.5 ? '#F59E0B' : '#EF4444';
        return (
          <Tooltip title={
            <div style={{ fontSize: 12 }}>
              <div>已填 {filled} 个属性：{grounded} 个照抄原文{filled - grounded > 0 ? `，${filled - grounded} 个是 AI 整理归纳的（建议点开原文核对是否正确）` : '，全部照抄原文'}</div>
              {hasMention && <div style={{ marginTop: 2 }}>实体出处：{mentionQuote.slice(0, 40)}…</div>}
              <div style={{ opacity: 0.7, marginTop: 2 }}>点击查看原文</div>
            </div>
          }>
            <span
              role="button"
              tabIndex={0}
              onClick={() => hasMention && openSourceView(
                r.doc_id,
                typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                mentionQuote,
                typeof mention?.page_no === 'number' ? mention.page_no : undefined,
                typeof mention?.section === 'string' ? mention.section : undefined,
              )}
              style={{ cursor: hasMention ? 'pointer' : 'default' }}
            >
              <Tag bordered={false} style={{ borderRadius: 99, color, borderColor: color, fontWeight: 600, fontSize: 11, marginInlineEnd: 0 }}>
                证据 {grounded}/{filled}
              </Tag>
              {hasMention && <FileTextOutlined style={{ color: '#0E7490', fontSize: 13, marginLeft: 4 }} />}
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: (
        <Tooltip title={<div style={{ fontSize: 12, lineHeight: 1.8 }}><div><b>质量分：这个节点的资料填得全不全？</b></div><div>只看「填没填」，不看「对不对」——对不对看左边的溯源列。</div><div>· 疾病节点：挂的关系条数占大头（0 条=不及格 / 1 条=50 分起步 / 2 条=满分 70），加上属性填充率（最多 30 分）</div><div>· 其他节点（症状/药品/检查等）：属性填了几个就算几分，填满 = 100%</div><div>分低 = 资料残缺，补属性或挂关系后会自动重算。</div></div>}>
          <span>质量分 ℹ️</span>
        </Tooltip>
      ),
      width: 115,
      sorter: (a: any, b: any) => storedScore(a) - storedScore(b),
      render: (_: any, r: any) => {
        const score = storedScore(r);
        const flags: string[] = Array.isArray(r.quality_flags)
          ? r.quality_flags
          : (() => { try { return JSON.parse(r.quality_flags || '[]'); } catch { return []; } })();
        const flagText = flags.map(f => GRAPH_QUALITY_FLAG_LABELS[f] || f).join('；');
        const color = score >= 80 ? '#10B981' : score >= 50 ? '#F59E0B' : '#EF4444';
        const bg = score >= 80 ? '#ECFDF5' : score >= 50 ? '#FFFBEB' : '#FEF2F2';
        const border = score >= 80 ? '#A7F3D0' : score >= 50 ? '#FDE68A' : '#FECACA';

        const expected = expectedPropsMap[r.label] || [];
        const filled = expected.length > 0
          ? expected.filter(k => String(r.properties?.[k] ?? '').trim()).length
          : Object.values(r.properties || {}).filter(v => String(v ?? '').trim()).length;
        const total = expected.length > 0 ? expected.length : Object.keys(r.properties || {}).length;

        const isDisease = (r.label || '').trim().toLowerCase() === 'disease' || (r.label || '').trim() === '疾病';
        const rels = relationsByNodeName[r.name] || [];
        const relCount = rels.length;
        // 无属性无关系（props_empty）：质量分为 0 只是噪音，如实标示
        // 「无属性」而不是红色 0%。
        if (flags.includes('props_empty') || (score === 0 && filled === 0 && relCount === 0)) {
          return (
            <Tooltip title="抽取未产出属性与关系，质量分不适用；补齐属性或挂上关系后自动计算">
              <span
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6,
                  padding: '2px 10px', borderRadius: 99,
                  background: '#F1F5F9', border: '1px solid #E2E8F0',
                  color: '#94A3B8', fontWeight: 600, fontSize: 12, cursor: 'default',
                }}
              >
                无属性
              </span>
            </Tooltip>
          );
        }

        return (
          <Tooltip
            title={
              <div style={{ fontSize: 12, lineHeight: 1.6 }}>
                <div style={{ fontWeight: 600, marginBottom: 4 }}>节点质量分：{score}%（落库时计算）</div>
                {isDisease ? (
                  <>
                    <div>• 拓扑关系：已连 {relCount} 条（0条=0 / 1条=50 / 2条及以上=70）</div>
                    <div>• 模板属性：已填 {filled}/{total} 项（填充率 × 30）</div>
                  </>
                ) : (
                  <>
                    <div>• 模板属性：已填 {filled}/{total} 项（填充率 × 100）</div>
                    {relCount > 0 && <div>• 拓扑关系：已连 {relCount} 条</div>}
                  </>
                )}
                {flagText && <div style={{ color: '#FCA5A5', marginTop: 4 }}>⚠️ 提示：{flagText}</div>}
              </div>
            }
          >
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                padding: '2px 10px',
                borderRadius: 99,
                background: bg,
                border: `1px solid ${border}`,
                color: color,
                fontWeight: 600,
                fontSize: 12,
                cursor: 'default',
              }}
            >
              <span style={{ width: 6, height: 6, borderRadius: '50%', background: color }} />
              {score}%
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: '源文档',
      dataIndex: 'doc_id',
      ellipsis: true,
      width: 200,
      render: (docId: string) => {
        const doc = docMap[docId];
        return doc ? (
          <Tooltip title={doc.filename}>
            <Space size={6}>
              <FileTextOutlined style={{ color: '#0E7490' }} />
              <Typography.Text style={{ fontSize: 13 }}>{doc.filename}</Typography.Text>
            </Space>
          </Tooltip>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{docId}</Typography.Text>
        );
      },
    },
    {
      title: '关系数',
      width: 85,
      render: (_: any, r: any) => <Badge count={(relationsByNodeName[r.name] || []).length} color="#0E7490" />,
    },
    {
      title: '提取时间',
      dataIndex: 'created_at',
      width: 155,
      render: (v: string) => <span style={{ color: '#64748B', fontSize: 12 }}>{formatTime(v)}</span>,
    },
    {
      title: '操作',
      width: 190,
      fixed: 'right' as const,
      render: (_: unknown, record: unknown) => {
        // antd 从 dataSource 推断的行类型不含 id/name/label；运行时行具备
        // 这些字段，按最小形状断言（MergeNodeRow）。
        const row = record as MergeNodeRow;
        return (
        <Space size={2}>
          <Button
            type="link"
            size="small"
            onClick={() => openNodeDrawer(row)}
          >
            审查
          </Button>

          <Popconfirm
            title={`同步节点 [${row.name}] 到业务库？`}
            description="将同步该节点及其关联关系写入业务库（zycdss.neo4j_node / neo4j_relationship）"
            okText="同步"
            cancelText="取消"
            onConfirm={() => executeSync([row.id])}
          >
            <Button type="link" size="small" icon={<CloudUploadOutlined />} style={{ color: '#0E7490' }}>
              同步
            </Button>
          </Popconfirm>
          <Popconfirm
            title={`删除节点 [${row.name}]?`}
            description="将同时清理所有关联关系与向量索引"
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={() => handleDeleteNode(row)}
          >
            <Button danger type="link" size="small" icon={<DeleteOutlined />}>删除</Button>
          </Popconfirm>
        </Space>
        );
      },
    },
  ];
  const currentRelations = selectedNode ? (relationsByNodeId[selectedNode.id] || []) : [];
  const syncedNodesCount = useMemo(() => {
    return allNodes.filter(n => n.is_synced).length;
  }, [allNodes]);

  const stats = [
    { title: '图谱节点总数', value: allNodes.length, color: '#16A34A', icon: <NodeIndexOutlined /> },
    { title: '平均质量分', value: `${avgNodeCoverage}%`, color: '#10B981', icon: <SafetyCertificateOutlined /> },
    { title: '图谱关系总数', value: relations.length + pendingRelations.length, color: '#6366F1', icon: <ShareAltOutlined /> },
    { title: '已同步业务库', value: syncedNodesCount, color: '#0E7490', icon: <CloudUploadOutlined /> },
    { title: '来源文档', value: docs.length, color: '#8B5CF6', icon: <FileTextOutlined /> },
  ];


  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Page header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 10, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>图谱节点实例</Typography.Title>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>图谱节点与关联关系统一维护，支持节点属性与关系审查修改及同步至业务库</Typography.Text>
        </div>
      </div>

      {/* Stats (compact single-line cards so the table keeps the height) */}
      <Row gutter={10} style={{ marginBottom: 10 }}>
        {stats.map(s => (
          <Col style={{ flex: '1 1 0', minWidth: 150 }} key={s.title}>
            <Card size="small" styles={{ body: { padding: '8px 14px' } }}>
              <Statistic
                title={s.title}
                value={s.value}
                prefix={<span style={{ color: s.color }}>{s.icon}</span>}
                valueStyle={{ color: '#0F172A', fontWeight: 600, fontSize: 18 }}
              />
            </Card>
          </Col>
        ))}
      </Row>

      {/* Query Filter Toolbar */}
      <div style={{ padding: '10px 14px', background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 12, marginBottom: 10 }}>

        <Space size="middle" wrap style={{ width: '100%' }}>
          <Select
            placeholder="源文档（全部）"
            style={{ width: 240 }}
            value={inputValues.docId}
            onChange={val => setInputValues(prev => ({ ...prev, docId: val }))}
            allowClear
            showSearch
            optionFilterProp="label"
            options={docs.map(d => ({ value: d.id, label: d.filename }))}
          />
          <Input
            placeholder="实体名称"
            prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
            style={{ width: 220, borderRadius: 99 }}
            value={inputValues.keyword}
            onChange={e => setInputValues(prev => ({ ...prev, keyword: e.target.value }))}
            onPressEnter={() => setQueryFilters({ ...inputValues })}
            allowClear
          />
          <Select
            placeholder="选择节点类型"
            style={{ width: 200 }}
            value={inputValues.nodeType}
            onChange={val => setInputValues(prev => ({ ...prev, nodeType: val }))}
            allowClear
            showSearch
            optionFilterProp="label"
            options={nodeTypeOptions}
          />
          <Select
            placeholder="状态"
            style={{ width: 130 }}
            value={inputValues.status}
            onChange={val => setInputValues(prev => ({ ...prev, status: val }))}
            options={[
              { value: 'all', label: '全部状态' },
              { value: 'pending', label: '待审核' },
              { value: 'synced', label: '已同步' },
              { value: 'unsynced', label: '未同步' },
            ]}
          />
          <Button type="primary" style={{ background: '#0E7490', borderRadius: 99 }} onClick={() => setQueryFilters({ ...inputValues })}>
            查询
          </Button>
          <Button
            style={{ borderRadius: 99 }}
            icon={<ReloadOutlined />}
            onClick={() => { setInputValues(DEFAULT_FILTERS); setQueryFilters(DEFAULT_FILTERS); }}
          >
            重置
          </Button>
          <Tooltip title="勾选待审核节点后通过；通过后即可同步业务库">
            <Button
              icon={<CheckOutlined />}
              style={{ borderRadius: 99, borderColor: '#52C41A', color: '#52C41A' }}
              loading={reviewing}
              disabled={pendingSelectedIds.length === 0}
              onClick={() => runReview(true)}
            >
              通过{pendingSelectedIds.length > 0 ? ` (${pendingSelectedIds.length})` : ''}
            </Button>
          </Tooltip>
          <Tooltip title="勾选待审核节点后驳回，直接删除这些节点及其孤立关系">
            <Button
              danger
              icon={<CloseOutlined />}
              style={{ borderRadius: 99 }}
              loading={reviewing}
              disabled={pendingSelectedIds.length === 0}
              onClick={() => runReview(false)}
            >
              驳回{pendingSelectedIds.length > 0 ? ` (${pendingSelectedIds.length})` : ''}
            </Button>
          </Tooltip>
          <Button
            type="primary"
            icon={<CloudUploadOutlined />}
            style={{ background: '#0E7490', borderRadius: 99 }}
            loading={bizSyncing}
            disabled={allNodes.length === 0}
            onClick={handleToolbarSync}
          >
            {selectedRowKeys.length > 0 ? `同步 (已选 ${selectedRowKeys.length} 项)` : '同步'}
          </Button>
          <Tooltip title="勾选多个同类型节点（如同一疾病的异名节点）后合并为一个">
            <Button
              icon={<NodeIndexOutlined />}
              style={{ borderRadius: 99 }}
              disabled={selectedRowKeys.length < 2}
              onClick={openMergeModal}
            >
              合并{selectedRowKeys.length >= 2 ? ` (已选 ${selectedRowKeys.length} 项)` : ''}
            </Button>
          </Tooltip>
          {selectedRowKeys.length > 0 && (
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              已选择 <b style={{ color: '#0E7490' }}>{selectedRowKeys.length}</b> 项
            </Typography.Text>
          )}
        </Space>
      </div>

      {/* Table card */}
      <Card
        style={{ flex: 1, overflow: 'hidden', borderRadius: 12, border: '1px solid #E5E7EB' }}
        styles={{ body: { padding: 0, height: '100%', display: 'flex', flexDirection: 'column' } }}
      >
        {filteredAllNodes.length === 0 && !loading ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="暂无节点数据。在「文档管理」提取图谱后，会出现在这里。"
            style={{ padding: '72px 0' }}
          />
        ) : (
          <Table
            columns={columns}
            dataSource={filteredAllNodes}
            rowKey="id"
            rowSelection={{
              selectedRowKeys,
              onChange: (keys) => setSelectedRowKeys(keys),
            }}
            className="borderless-table fill-table"
            pagination={{ defaultPageSize: 10, showSizeChanger: true, showTotal: total => `共 ${total} 条` }}
            scroll={{ x: 'max-content', y: 1 }}
          />
        )}
      </Card>

      {/* 审查抽屉 */}
      <Drawer
        title={
          <Space size={8}>
            <NodeIndexOutlined style={{ color: '#0E7490' }} />
            <Typography.Text strong style={{ fontSize: 16 }}>节点审查与修改</Typography.Text>
            {selectedNode?.is_synced ? (
              <Tag color="blue" bordered={false} style={{ borderRadius: 99 }}>已同步</Tag>
            ) : (
              <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未同步</Tag>
            )}
          </Space>
        }
        width={800}
        placement="right"
        onClose={() => setDrawerOpen(false)}
        open={drawerOpen}
        extra={
          <Button
            type="primary"
            icon={<SaveOutlined />}
            loading={savingDrawer}
            style={{ background: '#0E7490', borderRadius: 99 }}
            onClick={handleSaveOnly}
          >
            保存
          </Button>
        }
      >
        {selectedNode && (
          <Tabs
            defaultActiveKey="info"
            items={[
              {
                key: 'info',
                label: '基本信息与属性',
                children: (
                  <div style={{ paddingBottom: 24 }}>
                    {/* Meta info card */}
                    <div style={{ background: '#F8FAFC', padding: '16px 20px', borderRadius: 12, marginBottom: 20, border: '1px solid #E2E8F0' }}>
                      <Descriptions column={2} size="small" colon={false}>
                        <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>}>
                          {docMap[selectedNode.doc_id]?.filename || selectedNode.doc_id || '—'}
                        </Descriptions.Item>
                        <Descriptions.Item label={<span style={{ color: '#64748B' }}>抽取时间</span>}>
                          {formatTime(selectedNode.created_at)}
                        </Descriptions.Item>
                        <Descriptions.Item label={<span style={{ color: '#64748B' }}>质量分</span>}>
                          {(() => {
                            const score = storedScore(selectedNode);
                            const color = score >= 80 ? 'green' : score >= 50 ? 'orange' : 'red';
                            return <Tag color={color} bordered={false} style={{ borderRadius: 99, fontWeight: 600 }}>{score}%</Tag>;
                          })()}
                        </Descriptions.Item>
                        <Descriptions.Item label={<span style={{ color: '#64748B' }}>同步状态</span>}>
                          {selectedNode.is_synced ? <Tag color="blue">已同步</Tag> : <Tag color="default">未同步</Tag>}
                        </Descriptions.Item>
                        <Descriptions.Item label={<span style={{ color: '#64748B' }}>节点 ID</span>}>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{selectedNode.id}</Typography.Text>
                        </Descriptions.Item>
                      </Descriptions>
                    </div>

                    <Form layout="vertical" form={drawerForm}>
                      <Typography.Title level={5} style={{ margin: '0 0 14px', color: '#0F172A' }}>
                        实体信息
                      </Typography.Title>
                      
                      <Form.Item name="name" label={<span style={{ fontWeight: 600 }}>实体名称</span>} rules={[{ required: true, message: '实体名称必填' }]}>
                        <Input placeholder="输入实体名称" style={{ borderRadius: 8 }} />
                      </Form.Item>

                      <Row gutter={16}>
                        <Col span={14}>
                          <Form.Item name="label" label={<span style={{ fontWeight: 600 }}>节点类别</span>} rules={[{ required: true, message: '请选择类别' }]}>
                            <Select
                              placeholder="选择节点类别"
                              showSearch
                              allowClear
                              options={nodeTypeOptions}
                            />
                          </Form.Item>
                        </Col>
                        <Col span={10}>
                          <Form.Item
                            name="code"
                            label={<span style={{ fontWeight: 500 }}>编码 (Code)</span>}
                            extra={
                              String(selectedNode.dict_term_code || '').trim()
                                ? '已自动回填字典标准编码，清空后保存将移除编码'
                                : undefined
                            }
                          >
                            <Input placeholder="可选编码" style={{ borderRadius: 8 }} allowClear />
                          </Form.Item>
                        </Col>
                      </Row>

                      <Divider style={{ margin: '20px 0 16px' }} />

                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                        <Typography.Title level={5} style={{ margin: 0, color: '#0F172A' }}>
                          节点属性键值对
                          <Typography.Text type="secondary" style={{ fontSize: 13, fontWeight: 400, marginLeft: 8 }}>
                            （已填充 {Object.values(selectedNode.properties || {}).filter(v => String(v ?? '').trim()).length} 项）
                          </Typography.Text>
                        </Typography.Title>
                      </div>

                      {(() => {
                        // 溯源数据：evidence_json 结构化格式（dict）带 properties
                        // spans；旧格式（list）或缺失时属性无依据标记。JSON 来自
                        // 本地库 evidence_json 列，parse 后按已知形状一次断言。
                        interface EvidenceSpan { quote?: string; page_no?: number; section_title?: string; section?: string; score?: number; chunk_index?: number; }
                        interface EvidenceDoc { mention?: EvidenceSpan; properties?: Record<string, EvidenceSpan>; }
                        let evDoc: EvidenceDoc = {};
                        try {
                          const parsed: unknown = JSON.parse(selectedNode.evidence_json || '');
                          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                            evDoc = parsed as EvidenceDoc;
                          }
                        } catch { evDoc = {}; }
                        const propSpans = evDoc.properties || {};
                        const mention = evDoc.mention;
                        const spanQuote = (s: EvidenceSpan | undefined): string => (typeof s?.quote === 'string' ? s.quote : '');
                        const spanPage = (s: EvidenceSpan | undefined): number | undefined => (typeof s?.page_no === 'number' ? s.page_no : undefined);
                        const spanSection = (s: EvidenceSpan | undefined): string => (typeof s?.section_title === 'string' ? s.section_title : '');
                        const spanScore = (s: EvidenceSpan | undefined): number => (typeof s?.score === 'number' ? s.score : 0);
                        const mentionSection = typeof mention?.section === 'string' ? mention.section : '';
                        const mentionQuote = spanQuote(mention);
                        return (
                          <>
                            {mentionQuote && (
                              <div style={{ background: '#F0FDFA', border: '1px solid #CCFBF1', borderRadius: 8, padding: '8px 14px', marginBottom: 12, fontSize: 13 }}>
                                <Space size={6} wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                                  <Space size={6} wrap>
                                    <Typography.Text type="secondary">实体出处：</Typography.Text>
                                    {spanPage(mention) ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99 }}>第 {spanPage(mention)} 页</Tag> : null}
                                    {mentionSection ? <Tag bordered={false} style={{ borderRadius: 99 }}>{mentionSection}</Tag> : null}
                                  </Space>
                                </Space>
                                <Typography.Paragraph style={{ margin: '6px 0 0', color: '#0F172A' }} ellipsis={{ rows: 6, expandable: true, symbol: '展开' }}>
                                  {mentionQuote}
                                </Typography.Paragraph>
                              </div>
                            )}
                            <Form.List name="properties">
                              {(fields, { add, remove }) => (
                                <>
                                  {fields.map(({ key, name, ...restField }) => {
                                    const propKey = drawerForm.getFieldValue(['properties', name, 'key']);
                                    const span = propSpans[propKey];
                                    return (
                                      <div
                                        key={key}
                                        style={{
                                          display: 'flex',
                                          gap: 12,
                                          marginBottom: 12,
                                          alignItems: 'center',
                                          background: '#F8FAFC',
                                          padding: '10px 14px',
                                          borderRadius: 8,
                                          border: '1px solid #E2E8F0',
                                        }}
                                      >
                                        <Form.Item
                                          {...restField}
                                          name={[name, 'key']}
                                          rules={[{ required: true, message: '属性名必填' }]}
                                          style={{ width: '35%', marginBottom: 0 }}
                                        >
                                          <Input placeholder="属性名 (Key)" style={{ borderRadius: 6, fontSize: 13 }} />
                                        </Form.Item>
                                        <Form.Item
                                          {...restField}
                                          name={[name, 'value']}
                                          style={{ flex: 1, marginBottom: 0 }}
                                        >
                                          <Input.TextArea autoSize={{ minRows: 1, maxRows: 3 }} placeholder="属性值 (Value)" style={{ borderRadius: 6, fontSize: 13 }} />
                                        </Form.Item>
                                        {String(drawerForm.getFieldValue(['properties', name, 'value']) ?? '').trim() ? (
                                          span ? (
                                            <Tooltip title={
                                              <div>
                                                <div style={{ marginBottom: 4 }}>原文依据{spanPage(span) ? `（第 ${spanPage(span)} 页${spanSection(span) ? ` · ${spanSection(span)}` : ''}）` : ''}：</div>
                                                <div style={{ maxWidth: 360, whiteSpace: 'pre-wrap' }}>{spanQuote(span)}</div>
                                                <div style={{ marginTop: 4, opacity: 0.7 }}>对齐度 {(spanScore(span) * 100).toFixed(0)}% · 点击图标查看原文上下文</div>
                                              </div>
                                            }>
                                              <Button
                                                type="text"
                                                size="small"
                                                icon={<FileTextOutlined style={{ color: '#0E7490' }} />}
                                                style={{ padding: '4px 6px' }}
                                                onClick={() => openSourceView(
                                                  selectedNode.doc_id,
                                                  typeof span?.chunk_index === 'number' ? span.chunk_index : undefined,
                                                  spanQuote(span),
                                                  spanPage(span),
                                                  spanSection(span),
                                                )}
                                              />
                                            </Tooltip>
                                          ) : (
                                            <Tooltip title="无原文依据：模型改写或人工新增，建议人工核实">
                                              <Button type="text" size="small" icon={<ExclamationCircleOutlined style={{ color: '#D97706' }} />} style={{ padding: '4px 6px' }} />
                                            </Tooltip>
                                          )
                                        ) : null}
                                        <Button
                                          type="text"
                                          danger
                                          icon={<DeleteOutlined />}
                                          onClick={() => remove(name)}
                                          style={{ padding: '4px 8px' }}
                                        />
                                      </div>
                                    );
                                  })}
                                  <Button
                                    type="dashed"
                                    onClick={() => add()}
                                    block
                                    icon={<PlusOutlined />}
                                    style={{ borderRadius: 8, marginTop: 6 }}
                                  >
                                    添加自定义属性
                                  </Button>
                                </>
                              )}
                            </Form.List>
                          </>
                        );
                      })()}
                    </Form>
                  </div>
                ),
              },
              {
                key: 'relations',
                label: `关联关系维护 (${currentRelations.length})`,
                children: (
                  <div style={{ paddingBottom: 24 }}>
                    <Typography.Title level={5} style={{ margin: '0 0 14px', color: '#0F172A' }}>
                      已挂载关联关系
                    </Typography.Title>

                    {currentRelations.length === 0 ? (
                      <div style={{ background: '#F8FAFC', padding: 28, borderRadius: 10, border: '1px solid #E2E8F0', textAlign: 'center', color: '#94A3B8', fontSize: 13, marginBottom: 20 }}>
                        此节点暂无挂载关联关系
                      </div>
                    ) : (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 24 }}>
                        {currentRelations.map((r: any, i: number) => {
                          // 端点一律按节点 id 取类：同名异类节点（头痛=Symptom+Alias
                          // 两个实例）按名字查会显示错误副本的类别。
                          const otherId = r.direction === 'outbound' ? r.end_node_id : r.start_node_id;
                          const otherNode = allNodes.find(n => n.id === otherId);
                          const otherName = otherNode?.name
                            || (r.direction === 'outbound' ? r.end_node_name : r.start_node_name);
                          const otherCat = otherNode?.label || '';
                          const currentNodeName = selectedNode?.name || '';
                          const isEditing = editingRelId === r.id;
                          // 关系证据：新格式 dict {quote,page_no,section_title}，
                          // 旧格式 list [quote]。显示在关系行下方。
                          let relEvidence: { quote: string; page?: number; section?: string } | null = null;
                          try {
                            const parsedRel: unknown = JSON.parse(r.evidence_json || '');
                            if (parsedRel && typeof parsedRel === 'object' && !Array.isArray(parsedRel)) {
                              const doc = parsedRel as { quote?: unknown; page_no?: unknown; section_title?: unknown };
                              if (typeof doc.quote === 'string' && doc.quote.trim()) {
                                relEvidence = {
                                  quote: doc.quote,
                                  page: typeof doc.page_no === 'number' ? doc.page_no : undefined,
                                  section: typeof doc.section_title === 'string' ? doc.section_title : undefined,
                                };
                              }
                            } else if (Array.isArray(parsedRel) && typeof parsedRel[0] === 'string' && parsedRel[0].trim()) {
                              relEvidence = { quote: parsedRel[0] };
                            }
                          } catch { relEvidence = null; }

                          return (
                            <div
                              key={r.id || i}
                              style={{
                                background: '#FFFFFF',
                                padding: '14px 16px',
                                borderRadius: 10,
                                border: '1px solid #E2E8F0',
                                boxShadow: '0 1px 3px rgba(0,0,0,0.03)',
                              }}
                            >
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <Space size={8} wrap style={{ flex: 1 }}>
                                  {r.direction === 'inbound' && (
                                    <>
                                      <Typography.Text strong style={{ fontSize: 14 }}>
                                        {otherName}
                                      </Typography.Text>
                                      {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                                    </>
                                  )}
                                  {r.direction === 'outbound' && (
                                    <Tooltip title="当前审核节点">
                                      <Typography.Text strong style={{ fontSize: 14, color: '#0E7490' }}>
                                        {currentNodeName}
                                      </Typography.Text>
                                    </Tooltip>
                                  )}
                                  {isEditing ? (
                                    <Input
                                      size="small"
                                      value={editingRelName}
                                      onChange={e => setEditingRelName(e.target.value)}
                                      style={{ width: 140, borderRadius: 6 }}
                                      onPressEnter={() => handleUpdateRelationship(r.id, editingRelName)}
                                    />
                                  ) : (
                                    <Tooltip title={`关系名：这条边的语义（如「症状」= 左侧节点的症状是右侧节点）`}>
                                      <Typography.Text strong style={{ color: '#0891B2', fontSize: 13 }}>
                                        —&nbsp;{r.relation_name}&nbsp;→
                                      </Typography.Text>
                                    </Tooltip>
                                  )}
                                  {r.direction === 'inbound' && (
                                    <Tooltip title="当前审核节点">
                                      <Typography.Text strong style={{ fontSize: 14, color: '#0E7490' }}>
                                        {currentNodeName}
                                      </Typography.Text>
                                    </Tooltip>
                                  )}
                                  {r.direction === 'outbound' && (
                                    <>
                                      <Typography.Text strong style={{ fontSize: 14 }}>
                                        {otherName}
                                      </Typography.Text>
                                      {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                                    </>
                                  )}
                                </Space>

                                <Space size={4}>
                                  {isEditing ? (
                                    <>
                                      <Button type="link" size="small" style={{ color: '#0E7490' }} onClick={() => handleUpdateRelationship(r.id, editingRelName)}>
                                        保存
                                      </Button>
                                      <Button type="link" size="small" onClick={() => setEditingRelId(null)}>
                                        取消
                                      </Button>
                                    </>
                                  ) : (
                                    <Button
                                      type="link"
                                      size="small"
                                      onClick={() => { setEditingRelId(r.id); setEditingRelName(r.relation_name); }}
                                    >
                                      修改关系名
                                    </Button>
                                  )}
                                  <Popconfirm
                                    title="删除此关联关系?"
                                    onConfirm={() => handleDeleteRelationship(r)}
                                    okText="删除"
                                    okType="danger"
                                    cancelText="取消"
                                  >
                                    <Button type="link" danger size="small">
                                      删除
                                    </Button>
                                  </Popconfirm>
                                </Space>
                              </div>
                          {relEvidence?.quote && (
                            <div style={{ marginTop: 8, paddingTop: 8, borderTop: '1px dashed #E2E8F0' }}>
                              <Space size={6} wrap align="start">
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>依据：</Typography.Text>
                                {relEvidence.page ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99, fontSize: 11 }}>第 {relEvidence.page} 页</Tag> : null}
                                {relEvidence.section ? <Tag bordered={false} style={{ borderRadius: 99, fontSize: 11 }}>{relEvidence.section}</Tag> : null}
                              </Space>
                              <Typography.Paragraph style={{ margin: '4px 0 0', fontSize: 12, color: '#475569' }} ellipsis={{ rows: 5, expandable: true, symbol: '展开' }}>
                                {relEvidence.quote}
                              </Typography.Paragraph>
                            </div>
                          )}
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {/* New relationship form */}
                    <Card
                      size="small"
                      title={<span style={{ fontSize: 13, fontWeight: 600 }}>新建关联关系</span>}
                      style={{ borderRadius: 10, background: '#F8FAFC' }}
                    >
                      <Form form={newRelForm} layout="vertical" initialValues={{ direction: 'outbound' }}>
                        <Row gutter={12}>
                          <Col span={8}>
                            <Form.Item name="direction" label="方向" style={{ marginBottom: 12 }}>
                              <Select options={[
                                { value: 'outbound', label: `当前节点 → 目标节点` },
                                { value: 'inbound', label: `目标节点 → 当前节点` },
                              ]} />
                            </Form.Item>
                          </Col>
                          <Col span={16}>
                            <Form.Item name="target_node_id" label="目标节点" rules={[{ required: true, message: '请选择目标节点' }]} style={{ marginBottom: 12 }}>
                              <Select
                                placeholder="搜索并选择目标节点"
                                showSearch
                                optionFilterProp="label"
                                options={allNodes.filter(n => n.id !== selectedNode.id).map(n => ({
                                  value: n.id,
                                  label: `${n.name} (${labelToNameMap[n.label] || n.label})`,
                                }))}
                              />
                            </Form.Item>
                          </Col>
                        </Row>

                        <Form.Item name="relation_name" label="关系名称 (如: 常见症状 / 推荐用药)" rules={[{ required: true, message: '请输入关系名称' }]} style={{ marginBottom: 16 }}>
                          <Input placeholder="输入关系名称" style={{ borderRadius: 6 }} />
                        </Form.Item>

                        <Button type="primary" block icon={<PlusOutlined />} style={{ background: '#0E7490', borderRadius: 8 }} onClick={handleAddRelationship}>
                          添加关联关系
                        </Button>
                      </Form>
                    </Card>
                  </div>
                ),
              },
            ]}
          />
        )}
      </Drawer>

      {/* 溯源原文查看（RAG 式）：证据 chunk 前后文 + 引句高亮 */}
      <Modal
        open={sourceView.open}
        onCancel={() => setSourceView(prev => ({ ...prev, open: false }))}
        footer={null}
        width={720}
        title={
          <Space size={8}>
            <FileTextOutlined style={{ color: '#0E7490' }} />
            <span>溯源原文</span>
            {sourceView.page ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99 }}>第 {sourceView.page} 页</Tag> : null}
            {sourceView.section ? <Tag bordered={false} style={{ borderRadius: 99 }}>{sourceView.section}</Tag> : null}
          </Space>
        }
      >
        {sourceView.loading ? (
          <div style={{ padding: 32, textAlign: 'center', color: '#94A3B8' }}>加载原文中…</div>
        ) : sourceView.context.length === 0 ? (
          <Empty description="未找到原文切片（文档可能已重新解析，请重新抽取）" />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {sourceView.context.map(chunk => {
              const isAnchor = chunk.chunk_index === sourceView.chunkIndex;
              return (
                <div
                  key={chunk.chunk_index}
                  style={{
                    background: isAnchor ? '#F0FDFA' : '#F8FAFC',
                    border: `1px solid ${isAnchor ? '#99F6E4' : '#E2E8F0'}`,
                    borderRadius: 8,
                    padding: '10px 14px',
                  }}
                >
                  <Space size={6} wrap style={{ marginBottom: 4 }}>
                    <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                      {isAnchor ? '证据所在段落' : '上下文'}
                    </Typography.Text>
                    {chunk.page_no ? <Tag bordered={false} style={{ fontSize: 11, borderRadius: 99, padding: '0 6px' }}>第 {chunk.page_no} 页</Tag> : null}
                    {chunk.section_title ? <Typography.Text type="secondary" style={{ fontSize: 11 }}>{chunk.section_title}</Typography.Text> : null}
                  </Space>
                  <div style={{ fontSize: 13, lineHeight: 1.8, color: '#0F172A', whiteSpace: 'pre-wrap' }}>
                    {(() => {
                      // 空格归一化定位：解析期 chunk 与证据 quote 的空白差异
                      // （换行/全半角空格）会让裸 indexOf 落空；归一化后按
                      // 首段定位，再把归一化偏移映射回原文区间高亮。
                      if (!sourceView.quote) return chunk.content;
                      const norm = (s: string) => s.replace(/\s+/g, '');
                      const contentN = norm(chunk.content);
                      const quoteN = norm(sourceView.quote);
                      const probe = quoteN.slice(0, Math.min(30, quoteN.length));
                      const posN = contentN.indexOf(probe);
                      if (posN < 0) return chunk.content;
                      let count = -1, start = -1, end = -1;
                      for (let i = 0; i < chunk.content.length; i++) {
                        if (/\s/.test(chunk.content[i])) continue;
                        count++;
                        if (count === posN) start = i;
                        if (count === posN + quoteN.length - 1) { end = i + 1; break; }
                      }
                      if (start < 0 || end < 0) return chunk.content;
                      return (
                        <>
                          {chunk.content.slice(0, start)}
                          <mark style={{ background: '#FEF08A', padding: '0 2px', borderRadius: 3 }}>{chunk.content.slice(start, end)}</mark>
                          {chunk.content.slice(end)}
                        </>
                      );
                    })()}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Modal>

      {/* 业务库同步结果弹窗 */}
      <Modal
        open={!!bizSyncResult}
        title={<Space><CloudUploadOutlined style={{ color: '#0E7490' }} />图谱同步结果</Space>}
        footer={<Button onClick={() => setBizSyncResult(null)}>知道了</Button>}
        onCancel={() => setBizSyncResult(null)}
        width={620}
      >
        {bizSyncResult && (
          <div>
            <Alert
              type={bizSyncResult.failed.length > 0 ? 'warning' : 'success'}
              showIcon
              message={bizSyncResult.message}
              description={
                <div>
                  <div>目标表：{bizSyncResult.target}｜批次：{bizSyncResult.batch_id || '-'}</div>
                  <div>
                    节点 {bizSyncResult.total_nodes}（新增 {bizSyncResult.inserted_nodes} / 更新 {bizSyncResult.updated_nodes}）｜
                    关系 {bizSyncResult.total_relationships}（新增 {bizSyncResult.inserted_relationships} / 更新 {bizSyncResult.updated_relationships}）｜
                    失败 {bizSyncResult.failed.length}
                  </div>
                </div>
              }
            />
            {bizSyncResult.failed.length > 0 && (
              <div style={{ marginTop: 12, maxHeight: 200, overflowY: 'auto' }}>
                {bizSyncResult.failed.map((f, i) => (
                  <div key={i} style={{ fontSize: 12, marginBottom: 4 }}>
                    <Typography.Text type="danger">[{f.name || f.id}]</Typography.Text>：{f.reason}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </Modal>

      {/* 同病异名节点合并（工具栏入口）：勾选的多个同类型节点并入所选主名称 */}
      <Modal
        open={mergeCandidates.length >= 2}
        title={<Space><NodeIndexOutlined style={{ color: '#0E7490' }} />合并 {mergeCandidates.length} 个节点</Space>}
        onCancel={() => setMergeCandidates([])}
        onOk={handleMergeNodes}
        okText="合并"
        cancelText="取消"
        okButtonProps={{ disabled: !mergeTargetId, loading: merging }}
        width={560}
      >
        {mergeCandidates.length >= 2 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Alert
              type="info"
              showIcon
              message={`已勾选 ${mergeCandidates.length} 个同类型节点，选择主名称（保留者），其余并入`}
              description="被并入节点的关系全部迁移到主名称节点（重复边去重、自环删除），属性按主名称空缺补齐；被并入节点保留合并溯源标记。"
            />
            <Select
              showSearch
              placeholder="选择主名称节点（其余并入它）"
              value={mergeTargetId || undefined}
              onChange={setMergeTargetId}
              optionFilterProp="label"
              options={mergeCandidates.map(n => ({
                value: n.id,
                label: `${n.name}（${n.label}）`,
              }))}
            />
            <div style={{ fontSize: 12, color: '#64748B' }}>
              待合并：{mergeCandidates.filter(n => n.id !== mergeTargetId).map(n => n.name).join('、')}
            </div>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: '#334155' }}>
              <input
                type="checkbox"
                checked={mergeAlsoSynonym}
                onChange={e => setMergeAlsoSynonym(e.target.checked)}
              />
              把被并入的名称记入字典同义词（主名称有标准编码时生效，下一篇文档自动归并）
            </label>
          </div>
        )}
      </Modal>
    </div>
  );
}
