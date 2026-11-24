import {
  CheckOutlined,
  CloudUploadOutlined,
  DownOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  RobotOutlined,
} from '@ant-design/icons';
import {
  Button,
  Dropdown,
  Empty,
  Form,
  Input,
  Modal,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tooltip,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { listDocuments } from '../../api/documents';
import {
  aiReviewPending,
  createKgRelationship,
  deleteKgNode,
  deleteKgRelationship,
  getDiseaseKnowledge,
  getGeneratedKnowledge,
  getSyncReconcileSummary,
  kgAiAdoptRollback,
  kgReviewBatch,
  listExamBasisTerms,
  listKnowledgeTemplates,
  mergeGraphNodes,
  resolveExamBasisNode,
  syncGraphToBusiness,
  updateKgNode,
  updateKgRelationship,
  type DiseaseKnowledge,
  type ExamBasisTerm,
  type GraphSyncResult,
  type KnowledgeTemplate,
  type SyncReconcileSummary,
} from '../../api/knowledge';
import type { DocumentItem } from '../../types';
import type { RelationPropertyDefinition } from '../../utils/graphRelationProperties';
import type { DiseaseKnowledgeSection } from './DiseaseKnowledgePanel';
import { NodeAiReviewDialog, type NodeReviewScope, type ReviewableNode } from './NodeAiReview';
import {
  CUSTOM_RELATION,
  DEFAULT_FILTERS,
  errorText,
  relationPropertyValues,
  riskRank,
  type MergeNodeRow,
} from './graph/constants';
import { FilterToolbar } from './graph/FilterToolbar';
import { EditRelationModal, MergeNodesModal, NewRelationPropertiesModal, SyncResultModal } from './graph/GraphModals';
import { NodeReviewDrawer } from './graph/NodeReviewDrawer';
import { SourceViewModal, useSourceView } from './graph/SourceViewModal';
import { buildNodeTableColumns, type NodeTableRow } from './graph/nodeTableColumns';
import { toolbarSyncConfirm } from './graph/toolbarSyncConfirm';
import { useGraphMeta } from './graph/useGraphMeta';

/**
 * 图谱节点实例：单页全宽统一列表（无「图谱资产 / 待审核 / 专病发布」多 Tab 割裂）。
 * - 抽取出的正常节点（active）与被质检闸门拦截的待处理节点（pending）在同一张表中按状态筛选与维护；
 * - 点开「详情」抽屉可改属性/补标准码、核对原文（AI 核对原文）、管理/放行关系，或直接保存并放行；
 * - 「同步到 CDSS」作为唯一业务库同步出口，自动跳过待处理项并明确提示。
 */
export function GraphData() {
  const [searchParams] = useSearchParams();
  const linkedDocId = searchParams.get('doc_id') || undefined;
  const linkedStatus = searchParams.get('status') || (searchParams.get('view') === 'pending' ? 'pending' : undefined);

  const [nodes, setNodes] = useState<NodeTableRow[]>([]);
  const [relations, setRelations] = useState<any[]>([]);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [reconcileSummary, setReconcileSummary] = useState<SyncReconcileSummary | null>(null);
  const [loading, setLoading] = useState(false);

  // 筛选条件（即时生效，默认展示全部状态与全部类型）
  const [filters, setFilters] = useState<typeof DEFAULT_FILTERS>(() => ({
    ...DEFAULT_FILTERS,
    docId: linkedDocId,
    status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
  }));
  useEffect(() => {
    setFilters({
      ...DEFAULT_FILTERS,
      docId: linkedDocId,
      status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
    });
    setSelectedRowKeys([]);
  }, [linkedDocId, linkedStatus]);

  // 勾选
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);

  // 详情 / 编辑抽屉
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedNode, setSelectedNode] = useState<NodeTableRow | null>(null);
  const [drawerTab, setDrawerTab] = useState<'info' | 'relations' | DiseaseKnowledgeSection>('info');
  const [diseaseKnowledge, setDiseaseKnowledge] = useState<DiseaseKnowledge | null>(null);
  const [diseaseKnowledgeError, setDiseaseKnowledgeError] = useState<string | null>(null);
  const [savingDrawer, setSavingDrawer] = useState(false);

  // 关系弹窗
  const [editingRelId, setEditingRelId] = useState<string | null>(null);
  const [newRelPropertiesOpen, setNewRelPropertiesOpen] = useState(false);
  const [savingRelationship, setSavingRelationship] = useState(false);

  // AI 原文核对弹窗 & 待处理批量预审状态
  const [aiReviewScope, setAiReviewScope] = useState<NodeReviewScope>();
  const [aiBatchReviewing, setAiBatchReviewing] = useState(false);

  // 合并同类型节点弹窗
  const [mergeCandidates, setMergeCandidates] = useState<MergeNodeRow[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState('');
  const [mergeAlsoSynonym, setMergeAlsoSynonym] = useState(true);
  const [merging, setMerging] = useState(false);

  // ExamBasis 一键补本地字典弹窗
  const [resolveNode, setResolveNode] = useState<NodeTableRow | null>(null);
  const [resolveMode, setResolveMode] = useState<'new' | 'alias'>('new');
  const [resolveSubmitting, setResolveSubmitting] = useState(false);
  const [examTerms, setExamTerms] = useState<ExamBasisTerm[]>([]);
  const [examTermsLoading, setExamTermsLoading] = useState(false);
  const [resolveForm] = Form.useForm();

  // 原文查看弹窗
  const { sourceView, setSourceView, openSourceView } = useSourceView();

  // CDSS 业务同步状态
  const [bizSyncing, setBizSyncing] = useState(false);
  const [bizSyncResult, setBizSyncResult] = useState<GraphSyncResult | null>(null);

  const [drawerForm] = Form.useForm();
  const [newRelForm] = Form.useForm();
  const [newRelPropertiesForm] = Form.useForm();
  const [editRelForm] = Form.useForm();
  const newRelDirection = Form.useWatch('direction', newRelForm) || 'outbound';
  const newRelTargetId = Form.useWatch('target_node_id', newRelForm);
  const newRelType = Form.useWatch('relation_type', newRelForm);

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const [generated, docList, tpls, reconcile] = await Promise.all([
        getGeneratedKnowledge(2000, true),
        listDocuments(),
        listKnowledgeTemplates('graph'),
        getSyncReconcileSummary().catch(() => null),
      ]);
      const loadedNodes = (generated.kg_nodes || []) as NodeTableRow[];
      setNodes(loadedNodes);
      setRelations(generated.kg_relationships || []);
      setDocs(docList);
      setTemplates(tpls);
      setReconcileSummary(reconcile);
      setSelectedNode((prev) => (prev ? loadedNodes.find((n) => n.id === prev.id) || null : null));
    } catch {
      message.error('加载图谱数据失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  const docMap = useMemo(() => Object.fromEntries(docs.map((d) => [d.id, d])), [docs]);
  const diseaseNodeId =
    drawerOpen && selectedNode && selectedNode.status !== 'pending' && String(selectedNode.label || '').toLowerCase() === 'disease'
      ? selectedNode.id
      : undefined;

  useEffect(() => {
    setDiseaseKnowledge(null);
    setDiseaseKnowledgeError(null);
    if (!diseaseNodeId) return;
    const request = new AbortController();
    getDiseaseKnowledge(diseaseNodeId, request.signal)
      .then((data) => {
        if (!request.signal.aborted) setDiseaseKnowledge(data);
      })
      .catch((error) => {
        if (!request.signal.aborted) setDiseaseKnowledgeError(errorText(error));
      });
    return () => request.abort();
  }, [diseaseNodeId, relations]);

  // 全部节点（去重 + 排序：疾病置前，同级按风险优先级与时间倒序）
  const allNodes = useMemo(() => {
    const map = new Map<string, NodeTableRow>();
    nodes.forEach((n) => { if (n?.id) map.set(n.id, n); });
    return [...map.values()].sort((a, b) => {
      const diseaseFirst =
        (String(a?.label || '').toLowerCase() === 'disease' ? 0 : 1) -
        (String(b?.label || '').toLowerCase() === 'disease' ? 0 : 1);
      if (diseaseFirst !== 0) return diseaseFirst;
      const pendingFirst = (a.status === 'pending' ? 0 : 1) - (b.status === 'pending' ? 0 : 1);
      if (pendingFirst !== 0) return pendingFirst;
      const risk = riskRank(a) - riskRank(b);
      if (risk !== 0) return risk;
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    });
  }, [nodes]);

  const { relationOptionsFor, labelToNameMap, nodeTypeOptions } = useGraphMeta(templates, allNodes);

  const relationsByNodeId = useMemo(() => {
    const map: Record<string, any[]> = {};
    relations.forEach((r: any) => {
      (map[r.start_node_id] ||= []).push({ ...r, direction: 'outbound' });
      (map[r.end_node_id] ||= []).push({ ...r, direction: 'inbound' });
    });
    return map;
  }, [relations]);

  const counts = useMemo(() => {
    let pending = 0;
    let synced = 0;
    let unsynced = 0;
    for (const n of allNodes) {
      if (n.status === 'pending') pending += 1;
      else if (n.is_synced) synced += 1;
      else unsynced += 1;
    }
    return { all: allNodes.length, active: allNodes.length - pending, pending, synced, unsynced };
  }, [allNodes]);

  const activeRelsCount = useMemo(
    () => relations.filter((r) => r.status !== 'pending').length,
    [relations],
  );

  const filteredNodes = useMemo(() => {
    const kw = filters.keyword.trim().toLowerCase();
    return allNodes.filter((n) => {
      if (filters.status === 'pending' && n.status !== 'pending') return false;
      if (filters.status === 'synced' && (n.status === 'pending' || !n.is_synced)) return false;
      if (filters.status === 'unsynced' && (n.status === 'pending' || n.is_synced)) return false;
      if (filters.docId) {
        const srcIds: string[] = Array.isArray(n.source_doc_ids) && n.source_doc_ids.length > 0
          ? n.source_doc_ids
          : (n.doc_id ? [n.doc_id] : []);
        if (!srcIds.includes(filters.docId)) return false;
      }
      if (filters.nodeType) {
        if ((n.label || '').toLowerCase() !== filters.nodeType.toLowerCase()) return false;
      }
      if (kw) {
        const nameMatch = (n.name || '').toLowerCase().includes(kw);
        const codeMatch = String(n.dict_term_code || n.properties?.code || '').toLowerCase().includes(kw);
        if (!nameMatch && !codeMatch) return false;
      }
      return true;
    });
  }, [allNodes, filters]);

  const selectedNodes = useMemo(
    () => allNodes.filter((n) => selectedRowKeys.includes(n.id)),
    [allNodes, selectedRowKeys],
  );
  const selectedPendingNodes = useMemo(
    () => selectedNodes.filter((n) => n.status === 'pending'),
    [selectedNodes],
  );
  const selectedActiveNodes = useMemo(
    () => selectedNodes.filter((n) => n.status !== 'pending'),
    [selectedNodes],
  );

  // ── 详情抽屉 & 保存/放行 ────────────────────────────────────────────────

  const openNodeDrawer = (record: NodeTableRow) => {
    setSelectedNode(record);
    setDrawerTab('info');
    const propsList = Object.entries(record.properties || {}).map(([key, value]) => ({ key, value: String(value) }));
    drawerForm.setFieldsValue({
      name: record.name || '',
      label: record.label || '',
      code: String(record.dict_term_code || '').trim() || String(record.properties?.code || '') || '',
      properties: propsList,
    });
    newRelForm.resetFields();
    setEditingRelId(null);
    setDrawerOpen(true);
  };

  const saveDrawerNode = async (activate = false) => {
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
        ...(activate ? { status: 'active' } : {}),
      });
      message.success(activate ? '已保存并放行，可同步到 CDSS' : '保存成功');
      setDrawerOpen(false);
      await fetchData();
    } catch (err: any) {
      if (!err?.errorFields) message.error(`保存失败：${errorText(err)}`);
    } finally {
      setSavingDrawer(false);
    }
  };

  const approveNodes = async (nodeIds: string[]) => {
    if (!nodeIds.length) return;
    try {
      const res = await kgReviewBatch({ action: 'approve', node_ids: nodeIds });
      message.success(`已放行 ${res.nodes} 个节点`);
      setSelectedRowKeys((prev) => prev.filter((k) => !nodeIds.includes(String(k))));
      await fetchData();
    } catch (err) {
      message.error(`放行失败：${errorText(err)}`);
    }
  };

  // ── 关系 CRUD ───────────────────────────────────────────────────────────

  const newRelTarget = allNodes.find((node) => node.id === newRelTargetId);
  const newRelOptions = newRelTarget && selectedNode
    ? relationOptionsFor(
      newRelDirection === 'outbound' ? selectedNode.label : newRelTarget.label,
      newRelDirection === 'outbound' ? newRelTarget.label : selectedNode.label,
    )
    : [];
  const newRelDefinition = newRelOptions.find((relation) => relation.code === newRelType);
  const currentRelations = selectedNode ? (relationsByNodeId[selectedNode.id] || []) : [];
  const definitionForRelation = (relation: { start_node_id: string; end_node_id: string; relation_type: string }) => {
    const source = allNodes.find((node) => node.id === relation.start_node_id)?.label || '';
    const target = allNodes.find((node) => node.id === relation.end_node_id)?.label || '';
    return relationOptionsFor(source, target).find((definition) => definition.code === relation.relation_type);
  };
  const editingRelation = editingRelId ? currentRelations.find((relation) => relation.id === editingRelId) : undefined;
  const editingRelationFields = editingRelation ? definitionForRelation(editingRelation)?.properties || [] : [];

  const handleAddRelationship = async () => {
    if (!selectedNode || savingRelationship) return;
    try {
      const vals = await newRelForm.validateFields();
      const targetNode = allNodes.find((n) => n.id === vals.target_node_id);
      if (!targetNode) {
        message.warning('请选择目标节点');
        return;
      }
      const isOutbound = vals.direction === 'outbound';
      const definition = newRelOptions.find((relation) => relation.code === vals.relation_type);
      const customName = String(vals.relation_name || '').trim();
      if (!definition && (vals.relation_type !== CUSTOM_RELATION || !customName)) {
        message.warning('请选择关系类型或填写自定义关系名称');
        return;
      }
      setSavingRelationship(true);
      await createKgRelationship({
        doc_id: selectedNode.doc_id || undefined,
        start_node_id: isOutbound ? selectedNode.id : targetNode.id,
        start_node_name: isOutbound ? selectedNode.name : targetNode.name,
        end_node_id: isOutbound ? targetNode.id : selectedNode.id,
        end_node_name: isOutbound ? targetNode.name : selectedNode.name,
        relation_type: definition?.code || customName,
        relation_name: definition ? definition.name || definition.code : customName,
        properties: relationPropertyValues(definition?.properties || [], newRelForm.getFieldValue('properties')),
        status: 'active',
      });
      message.success('已添加关联关系');
      newRelForm.resetFields();
      await fetchData();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(`添加关系失败：${errorText(err)}`);
    } finally {
      setSavingRelationship(false);
    }
  };

  const handleUpdateRelationship = async (
    relation: { id: string; properties?: Record<string, unknown> },
    fields: RelationPropertyDefinition[],
  ) => {
    if (savingRelationship) return;
    try {
      const values = await editRelForm.validateFields();
      setSavingRelationship(true);
      await updateKgRelationship(relation.id, {
        relation_name: values.relation_name.trim(),
        ...(fields.length && { properties: relationPropertyValues(fields, values.properties, relation.properties) }),
      });
      message.success('关联关系已更新');
      setEditingRelId(null);
      await fetchData();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(`更新关系失败：${errorText(err)}`);
    } finally {
      setSavingRelationship(false);
    }
  };

  const handleApproveRelationship = async (rel: { id: string }) => {
    try {
      await updateKgRelationship(rel.id, { status: 'active' });
      message.success('关联关系已放行');
      await fetchData();
    } catch (err) {
      message.error(`放行失败：${errorText(err)}`);
    }
  };

  const handleDeleteRelationship = async (rel: { id: string }) => {
    try {
      await deleteKgRelationship(rel.id);
      message.success('关系已删除');
      await fetchData();
    } catch (err) {
      message.error(`删除失败：${errorText(err)}`);
    }
  };

  // ── ExamBasis 一键补本地所见字典 ────────────────────────────────────────

  const openResolveExamBasis = (row: NodeTableRow) => {
    setResolveNode(row);
    setResolveMode('new');
    resolveForm.setFieldsValue({
      canonical_name: row.name || '',
      canonical_code: '',
      aliases: '',
      target_term_id: undefined,
      activate: true,
    });
    setExamTermsLoading(true);
    listExamBasisTerms()
      .then((res) => setExamTerms(res.items || []))
      .catch(() => setExamTerms([]))
      .finally(() => setExamTermsLoading(false));
  };

  const submitResolveExamBasis = async () => {
    if (!resolveNode) return;
    try {
      const values = await resolveForm.validateFields();
      setResolveSubmitting(true);
      const rawAliases = String(values.aliases || '')
        .split(/[,，;；|]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await resolveExamBasisNode(resolveNode.id, {
        mode: resolveMode,
        canonical_name: resolveMode === 'new' ? values.canonical_name : undefined,
        canonical_code: resolveMode === 'new' ? values.canonical_code || undefined : undefined,
        aliases: rawAliases,
        target_term_id: resolveMode === 'alias' ? values.target_term_id : undefined,
        activate: values.activate !== false,
      });
      message.success(
        `已补入本地词典「${res.term.name}」：挂码 ${res.matched_nodes} 节点（放行 ${res.activated_nodes}），依据边放行 ${res.activated_relationships}/${res.updated_relationships}`,
      );
      setResolveNode(null);
      setDrawerOpen(false);
      await fetchData();
    } catch (err) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(`补字典失败：${errorText(err)}`);
    } finally {
      setResolveSubmitting(false);
    }
  };

  // ── AI 核对原文 & 待处理项批量 AI 预审 ──────────────────────────────────

  const showAiScope = (nodesToReview: ReviewableNode[], title?: string) => {
    if (!nodesToReview.length) return;
    setAiReviewScope({
      title,
      nodes: nodesToReview.map((node) => ({
        ...node,
        documentName: node.doc_id ? docMap[node.doc_id]?.filename : undefined,
      })),
    });
  };

  const runPendingAiPrecheck = async () => {
    if (!filters.docId) {
      message.warning('AI 批量预审按文档执行，请先在左侧选择「来源文档」');
      return;
    }
    setAiBatchReviewing(true);
    try {
      const res = await aiReviewPending(filters.docId, { reviewAll: true, onlyUnreviewed: true });
      message.success(
        `AI 预审完成：节点 ${res.reviewed_nodes}/${res.pending_nodes}，关系 ${res.reviewed_relationships}/${res.pending_relationships}`,
      );
      await fetchData();
    } catch (err) {
      message.error(`AI 预审失败：${errorText(err)}`);
    } finally {
      setAiBatchReviewing(false);
    }
  };

  const applyPendingAiVerdict = (action: 'approve' | 'reject') => {
    if (!filters.docId) {
      message.warning('请先选择「来源文档」后再批量采纳 AI 建议');
      return;
    }
    const verb = action === 'approve' ? '放行' : '拒绝';
    Modal.confirm({
      title: `确认按 AI 预审建议批量${verb}？`,
      content: `将处理所选文档中 AI 建议${verb}的待处理节点与关系。`,
      okText: `确认${verb}`,
      okButtonProps: action === 'reject' ? { danger: true } : undefined,
      onOk: async () => {
        const res = await kgReviewBatch({ action, doc_id: filters.docId, only_ai_verdict: action });
        message.success(`已${verb}：节点 ${res.nodes}，关系 ${res.relationships}`);
        await fetchData();
      },
    });
  };

  const rollbackAiAdopted = () => {
    Modal.confirm({
      title: '确认回滚 AI 批量采纳？',
      content: `将把${filters.docId ? '所选文档中' : '全部'}由 AI 采纳放行的节点和关系退回待处理，人工审核结果不受影响。`,
      okText: '确认回滚',
      okButtonProps: { danger: true },
      onOk: async () => {
        const res = await kgAiAdoptRollback(filters.docId ? { doc_id: filters.docId } : {});
        if (res.invalidation_failed) {
          message.warning(res.invalidation_detail || '业务库数据失效未确认，请稍后核对');
        } else {
          message.success(`已回滚：节点 ${res.nodes}，关系 ${res.relationships}`);
        }
        await fetchData();
      },
    });
  };

  // ── 同步到 CDSS / 合并 / 删除 ───────────────────────────────────────────

  const executeSync = async (nodeIds?: string[]) => {
    setBizSyncing(true);
    try {
      message.loading({ content: '正在同步图谱节点与关系到 CDSS 业务库…', key: 'kg_biz_sync', duration: 0 });
      const res = await syncGraphToBusiness(nodeIds ? { node_ids: nodeIds } : {});
      setBizSyncResult(res);
      message.destroy('kg_biz_sync');
      message.success(
        `同步完成：节点新增 ${res.inserted_nodes} / 更新 ${res.updated_nodes}，关系新增 ${res.inserted_relationships} / 更新 ${res.updated_relationships}`,
      );
      setSelectedRowKeys([]);
      await fetchData();
    } catch (err) {
      message.destroy('kg_biz_sync');
      message.error(`同步失败：${errorText(err)}`);
    } finally {
      setBizSyncing(false);
    }
  };

  const handleToolbarSync = () =>
    toolbarSyncConfirm({ selectedRowKeys, filteredNodes, allNodes, executeSync });

  const openMergeModal = () => {
    const labels = new Set(selectedNodes.map((n) => n.label));
    if (selectedNodes.length < 2) {
      message.warning('请先勾选至少 2 个要合并的节点');
      return;
    }
    if (labels.size > 1) {
      message.warning('只能合并同类型节点（当前勾选包含多种类型）');
      return;
    }
    setMergeCandidates(selectedNodes);
    setMergeTargetId('');
    setMergeAlsoSynonym(true);
  };

  const handleMergeNodes = async () => {
    const sources = mergeCandidates.filter((n) => n.id !== mergeTargetId);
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
      const mergedIds = new Set(sources.map((s) => s.id));
      setMergeCandidates([]);
      setSelectedRowKeys((prev) => prev.filter((k) => !mergedIds.has(String(k))));
      await fetchData();
    } catch (err) {
      message.error(`合并失败（已完成 ${ok}/${sources.length}）：${errorText(err)}`);
      await fetchData();
    } finally {
      setMerging(false);
    }
  };

  const handleDeleteNode = async (node: NodeTableRow) => {
    try {
      const result = await deleteKgNode(node.id);
      message.success(`节点「${node.name}」已删除（清理 ${result.deleted_kg_relationships} 条关联关系）`);
      setSelectedRowKeys((prev) => prev.filter((k) => k !== node.id));
      await fetchData();
    } catch (err) {
      message.error(`删除失败：${errorText(err)}`);
    }
  };

  const columns = buildNodeTableColumns({
    labelToNameMap,
    docMap,
    relationsByNodeId,
    openSourceView,
    openNodeDrawer,
    openResolveExamBasis,
    approveNode: (row) => void approveNodes([row.id]),
    executeSync,
    handleDeleteNode,
  });

  const codedRate = reconcileSummary?.dict_coverage?.coded_rate;
  const outdatedSync = reconcileSummary?.nodes?.outdated_sync ?? 0;

  return (
    <>
      <div className="tpl-main">
        <div className="tpl-main-header">
          <div style={{ minWidth: 0 }}>
            <h2 className="tpl-main-title">图谱节点实例</h2>
            <div className="tpl-meta-row">
              <span>可同步节点 {counts.active} · 关系 {activeRelsCount}</span>
              {counts.pending > 0 && (
                <Tooltip title="抽取时因缺标准字典码等原因被拦下的条目；点击筛选查看并补码放行">
                  <span
                    className="tpl-meta-item"
                    style={{ color: '#b45309', cursor: 'pointer', fontWeight: 500 }}
                    onClick={() =>
                      setFilters((prev) => ({
                        ...prev,
                        status: prev.status === 'pending' ? 'all' : 'pending',
                      }))
                    }
                  >
                    <span className="tpl-dot tpl-dot-warn" />
                    <span>待处理 {counts.pending}</span>
                  </span>
                </Tooltip>
              )}
              <span className="tpl-meta-item">
                <span className="tpl-dot tpl-dot-ok" />
                <span>
                  已同步 {counts.synced}
                  {outdatedSync > 0 ? `（${outdatedSync} 条变更待重推）` : ''}
                </span>
              </span>
              {codedRate != null && (
                <Tooltip
                  title={`已挂标准码 ${reconcileSummary?.dict_coverage.coded_nodes} / ${reconcileSummary?.dict_coverage.active_nodes}`}
                >
                  <span>字典挂码率 {(codedRate * 100).toFixed(0)}%</span>
                </Tooltip>
              )}
            </div>
          </div>

          <Space size={8} wrap>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void fetchData()}>
              刷新
            </Button>
            {selectedNodes.length >= 2 && (
              <Button icon={<NodeIndexOutlined />} onClick={openMergeModal}>
                合并 ({selectedNodes.length})
              </Button>
            )}
            {selectedNodes.length > 0 && (
              <Button
                icon={<RobotOutlined />}
                onClick={() => showAiScope(selectedNodes, '已选图谱节点')}
              >
                AI 核对 ({selectedNodes.length})
              </Button>
            )}
            {selectedPendingNodes.length > 0 && (
              <Button
                icon={<CheckOutlined />}
                onClick={() => void approveNodes(selectedPendingNodes.map((n) => n.id))}
              >
                批量放行 ({selectedPendingNodes.length})
              </Button>
            )}
            <Tooltip title="仅同步已放行节点；勾选同步已选，未勾选按当前筛选或全量同步到 CDSS 业务库">
              <Button
                type="primary"
                icon={<CloudUploadOutlined />}
                loading={bizSyncing}
                disabled={counts.active === 0}
                onClick={handleToolbarSync}
              >
                {selectedActiveNodes.length > 0
                  ? `同步已选 (${selectedActiveNodes.length})`
                  : '同步到 CDSS'}
              </Button>
            </Tooltip>
          </Space>
        </div>

        <FilterToolbar
          docs={docs}
          filters={filters}
          onChange={setFilters}
          onReset={() => {
            setFilters(DEFAULT_FILTERS);
            setSelectedRowKeys([]);
          }}
          nodeTypeOptions={nodeTypeOptions}
          counts={counts}
          filteredCount={filteredNodes.length}
          selectedCount={selectedRowKeys.length}
          extraRight={
            filters.status === 'pending' && counts.pending > 0 ? (
              <Dropdown
                trigger={['click']}
                menu={{
                  items: [
                    { key: 'run', label: '按所选文档 AI 批量预审', onClick: () => void runPendingAiPrecheck() },
                    { key: 'approve', label: '采纳 AI 建议放行', onClick: () => applyPendingAiVerdict('approve') },
                    { key: 'reject', label: '采纳 AI 建议拒绝', danger: true, onClick: () => applyPendingAiVerdict('reject') },
                    { type: 'divider' },
                    { key: 'rollback', label: '回滚 AI 批量采纳', danger: true, onClick: rollbackAiAdopted },
                  ],
                }}
              >
                <Button size="small" loading={aiBatchReviewing}>
                  AI 批量预审 <DownOutlined />
                </Button>
              </Dropdown>
            ) : null
          }
        />

        <div className="tpl-table-wrap">
          <Table<NodeTableRow>
            className="borderless-table"
            size="middle"
            rowKey="id"
            loading={loading}
            columns={columns}
            dataSource={filteredNodes}
            rowSelection={{
              selectedRowKeys,
              onChange: (keys) => setSelectedRowKeys(keys),
            }}
            onRow={(row) => ({
              onDoubleClick: () => openNodeDrawer(row),
              style: { cursor: 'pointer' },
            })}
            pagination={{
              defaultPageSize: 15,
              showSizeChanger: true,
              pageSizeOptions: [15, 30, 50, 100],
              showTotal: (total) => `共 ${total} 条`,
            }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={
                    allNodes.length === 0
                      ? '暂无节点数据，在「文档管理」提取图谱后会出现在这里'
                      : '当前筛选条件下暂无匹配节点'
                  }
                />
              ),
            }}
          />
        </div>
      </div>

      {/* 统一节点详情 / 编辑 / 放行抽屉 */}
      <NodeReviewDrawer
        drawerOpen={drawerOpen}
        setDrawerOpen={setDrawerOpen}
        selectedNode={selectedNode}
        overviewOnly={false}
        drawerTab={drawerTab}
        setDrawerTab={setDrawerTab}
        diseaseNodeId={diseaseNodeId}
        savingDrawer={savingDrawer}
        handleSaveOnly={() => void saveDrawerNode(false)}
        handleSaveAndApprove={() => void saveDrawerNode(true)}
        onAiVerify={(node) => showAiScope([node])}
        onResolveExamBasis={openResolveExamBasis}
        docMap={docMap}
        drawerForm={drawerForm}
        nodeTypeOptions={nodeTypeOptions}
        openSourceView={openSourceView}
        currentRelations={currentRelations}
        allNodes={allNodes}
        labelToNameMap={labelToNameMap}
        definitionForRelation={definitionForRelation}
        newRelForm={newRelForm}
        newRelPropertiesForm={newRelPropertiesForm}
        setNewRelPropertiesOpen={setNewRelPropertiesOpen}
        newRelTarget={newRelTarget}
        newRelOptions={newRelOptions}
        newRelDefinition={newRelDefinition}
        newRelType={newRelType}
        newRelDirection={newRelDirection}
        editRelForm={editRelForm}
        setEditingRelId={setEditingRelId}
        handleApproveRelationship={(rel) => void handleApproveRelationship(rel)}
        handleDeleteRelationship={(rel) => void handleDeleteRelationship(rel)}
        savingRelationship={savingRelationship}
        handleAddRelationship={() => void handleAddRelationship()}
        diseaseKnowledge={diseaseKnowledge}
        diseaseKnowledgeError={diseaseKnowledgeError}
      />

      {/* AI 核对原文弹窗 */}
      <NodeAiReviewDialog
        scope={aiReviewScope}
        onClose={() => setAiReviewScope(undefined)}
        onOpenSource={(node, source) => {
          if (!node.doc_id) return;
          void openSourceView(
            node.doc_id,
            source.chunk_index,
            source.quote,
            source.page_no ?? undefined,
            source.section_title ?? undefined,
          );
        }}
      />

      {/* ExamBasis 一键补本地所见字典弹窗 */}
      <Modal
        title={`补入检查所见本地词典 · ${resolveNode?.name || ''}`}
        open={Boolean(resolveNode)}
        onCancel={() => setResolveNode(null)}
        onOk={() => void submitResolveExamBasis()}
        confirmLoading={resolveSubmitting}
        okText="写入字典并放行"
        cancelText="取消"
        destroyOnClose
      >
        <Form form={resolveForm} layout="vertical" size="small">
          <Form.Item label="收录方式">
            <Radio.Group value={resolveMode} onChange={(e) => setResolveMode(e.target.value)}>
              <Radio value="new">新增标准词</Radio>
              <Radio value="alias">归入已有词条别名</Radio>
            </Radio.Group>
          </Form.Item>
          {resolveMode === 'new' ? (
            <>
              <Form.Item
                label="规范所见名"
                name="canonical_name"
                rules={[{ required: true, message: '请输入规范所见名' }]}
              >
                <Input placeholder="例如：ST段弓背向上型抬高" />
              </Form.Item>
              <Form.Item label="标准编码（留空自动按规范名生成）" name="canonical_code">
                <Input placeholder="留空自动生成，如 st段弓背向上型抬高" />
              </Form.Item>
              <Form.Item label="附加别名（可选，逗号分隔）" name="aliases">
                <Input placeholder="例如：ST段抬高, 弓背抬高" />
              </Form.Item>
            </>
          ) : (
            <Form.Item
              label="归入目标标准词"
              name="target_term_id"
              rules={[{ required: true, message: '请选择已有标准词' }]}
            >
              <Select
                showSearch
                loading={examTermsLoading}
                optionFilterProp="label"
                placeholder="搜索并选择已有检查所见标准词"
                options={examTerms.map((t) => ({
                  value: t.id,
                  label: `${t.name} (${t.code})${t.aliases.length ? ` · 别名: ${t.aliases.slice(0, 3).join(' / ')}` : ''}`,
                }))}
              />
            </Form.Item>
          )}
          <Form.Item label="挂码后自动放行该节点及关联依据边" name="activate" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <NewRelationPropertiesModal
        newRelPropertiesOpen={newRelPropertiesOpen}
        setNewRelPropertiesOpen={setNewRelPropertiesOpen}
        newRelPropertiesForm={newRelPropertiesForm}
        newRelForm={newRelForm}
        newRelDefinition={newRelDefinition}
      />

      <EditRelationModal
        editingRelation={editingRelation}
        editingRelationFields={editingRelationFields}
        setEditingRelId={setEditingRelId}
        handleUpdateRelationship={handleUpdateRelationship}
        editRelForm={editRelForm}
        savingRelationship={savingRelationship}
      />

      <SourceViewModal sourceView={sourceView} setSourceView={setSourceView} />

      <SyncResultModal bizSyncResult={bizSyncResult} setBizSyncResult={setBizSyncResult} />

      <MergeNodesModal
        mergeCandidates={mergeCandidates}
        setMergeCandidates={setMergeCandidates}
        mergeTargetId={mergeTargetId}
        setMergeTargetId={setMergeTargetId}
        mergeAlsoSynonym={mergeAlsoSynonym}
        setMergeAlsoSynonym={setMergeAlsoSynonym}
        handleMergeNodes={handleMergeNodes}
        merging={merging}
      />
    </>
  );
}
