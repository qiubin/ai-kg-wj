import {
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
import {
  NodeAiReviewDialog,
  type NodeReviewScope,
  type PropertyPatchItem,
  type ReviewableNode,
} from './NodeAiReview';
import {
  buildEditableRelationFields,
  CUSTOM_RELATION,
  DEFAULT_FILTERS,
  errorText,
  relationPropertyValues,
  storedScore,
  type MergeNodeRow,
} from './graph/constants';
import { FilterToolbar } from './graph/FilterToolbar';
import { EditRelationModal, MergeNodesModal, NewRelationPropertiesModal, SyncResultModal } from './graph/GraphModals';
import { NodeReviewDrawer, type DrawerHistoryItem, type NodeDrawerTab } from './graph/NodeReviewDrawer';
import { SourceViewModal, useSourceView } from './graph/SourceViewModal';
import { buildNodeTableColumns, type NodeTableRow } from './graph/nodeTableColumns';
import { buildRelatedNodeEntries, toRelatedReviewableNodes } from './graph/relatedNodes';
import { toolbarSyncConfirm } from './graph/toolbarSyncConfirm';
import { useGraphMeta } from './graph/useGraphMeta';

/**
 * 图谱节点实例：单页全宽统一列表。
 * - 抽取出的全部节点与被质检标记的问题节点在同一张表中维护，问题原因以中文标签明确标注（如「缺字典码」「原句未提该病名」等）；
 * - 点开「审核」抽屉可改属性/补标准码、核对原文、管理关系，保存即确认；
 * - 点「同步」即自动确认并直接推送节点、关系及对应病种的依据标准与组合规则到 CDSS 业务库。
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

  // 筛选条件（即时生效，默认查询疾病类型，URL 显式带 pending 时放开类型以便查看全部待核对项）
  const [filters, setFilters] = useState<typeof DEFAULT_FILTERS>(() => ({
    ...DEFAULT_FILTERS,
    docId: linkedDocId,
    nodeType: linkedStatus === 'pending' ? undefined : DEFAULT_FILTERS.nodeType,
    status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
  }));
  useEffect(() => {
    setFilters({
      ...DEFAULT_FILTERS,
      docId: linkedDocId,
      nodeType: linkedStatus === 'pending' ? undefined : DEFAULT_FILTERS.nodeType,
      status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
    });
    setSelectedRowKeys([]);
  }, [linkedDocId, linkedStatus]);

  // 勾选
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);

  // 详情 / 编辑抽屉（支持从关联节点钻取审核与返回上一节点）
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedNode, setSelectedNode] = useState<NodeTableRow | null>(null);
  const [drawerTab, setDrawerTab] = useState<NodeDrawerTab>('info');
  const [drawerHistory, setDrawerHistory] = useState<DrawerHistoryItem[]>([]);
  const [diseaseKnowledge, setDiseaseKnowledge] = useState<DiseaseKnowledge | null>(null);
  const [diseaseKnowledgeError, setDiseaseKnowledgeError] = useState<string | null>(null);
  const [savingDrawer, setSavingDrawer] = useState(false);
  const [adoptingConflictKey, setAdoptingConflictKey] = useState<string | null>(null);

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

  const fetchData = useCallback(async (): Promise<NodeTableRow[] | undefined> => {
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
      return loadedNodes;
    } catch {
      message.error('加载图谱数据失败');
      return undefined;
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

  // 全部节点（去重 + 默认排序：有标准编码优先，再按可信度由高到低，同级字典码与疾病优先、时间倒序）
  const allNodes = useMemo(() => {
    const map = new Map<string, NodeTableRow>();
    nodes.forEach((n) => { if (n?.id) map.set(n.id, n); });
    const hasDictCode = (n: NodeTableRow) =>
      typeof n.dict_term_code === 'string' && n.dict_term_code.trim().length > 0;
    const hasStandardCode = (n: NodeTableRow) => {
      if (hasDictCode(n)) return true;
      const propCode = typeof n.properties?.code === 'string' ? n.properties.code.trim() : '';
      const propIcd = typeof n.properties?.icd10 === 'string' ? n.properties.icd10.trim() : '';
      return Boolean(propCode || propIcd);
    };
    return [...map.values()].sort((a, b) => {
      const codedDiff = Number(hasStandardCode(b)) - Number(hasStandardCode(a));
      if (codedDiff !== 0) return codedDiff;
      const scoreDiff = storedScore(b) - storedScore(a);
      if (scoreDiff !== 0) return scoreDiff;
      const dictDiff = Number(hasDictCode(b)) - Number(hasDictCode(a));
      if (dictDiff !== 0) return dictDiff;
      const diseaseFirst =
        (String(a?.label || '').toLowerCase() === 'disease' ? 0 : 1) -
        (String(b?.label || '').toLowerCase() === 'disease' ? 0 : 1);
      if (diseaseFirst !== 0) return diseaseFirst;
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    });
  }, [nodes]);

  const { relationOptionsFor, labelToNameMap, nodeTypeOptions, propLabelMap } = useGraphMeta(templates, allNodes);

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
      if (n.is_synced) synced += 1;
      else unsynced += 1;
    }
    return { all: allNodes.length, active: allNodes.length - pending, pending, synced, unsynced };
  }, [allNodes]);

  const filteredNodes = useMemo(() => {
    const kw = filters.keyword.trim().toLowerCase();
    return allNodes.filter((n) => {
      if (filters.status === 'pending' && n.status !== 'pending') return false;
      if (filters.status === 'synced' && !n.is_synced) return false;
      if (filters.status === 'unsynced' && n.is_synced) return false;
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

  // ── 审核抽屉、钻取导航 & 保存即确认 ─────────────────────────────────────

  const populateDrawerForm = (record: NodeTableRow) => {
    const propsList = Object.entries(record.properties || {}).map(([key, value]) => ({
      key,
      value: String(value ?? ''),
    }));
    drawerForm.setFieldsValue({
      name: record.name || '',
      label: record.label || '',
      code: String(record.dict_term_code || '').trim() || String(record.properties?.code || '') || '',
      properties: propsList,
    });
    newRelForm.resetFields();
    setEditingRelId(null);
  };

  const openNodeDrawer = (record: NodeTableRow) => {
    setDrawerHistory([]);
    setSelectedNode(record);
    setDrawerTab('info');
    populateDrawerForm(record);
    setDrawerOpen(true);
  };

  const closeNodeDrawer = () => {
    setDrawerOpen(false);
    setDrawerHistory([]);
  };

  const navigateDrawerBack = (targetIndex?: number) => {
    if (!drawerHistory.length) return;
    const idx = targetIndex === undefined ? drawerHistory.length - 1 : targetIndex;
    if (idx < 0 || idx >= drawerHistory.length) return;
    const targetItem = drawerHistory[idx];
    const nextHistory = drawerHistory.slice(0, idx);
    const prevNode = allNodes.find((n) => n.id === targetItem.nodeId);
    setDrawerHistory(nextHistory);
    if (!prevNode) {
      message.warning(`节点「${targetItem.nodeName}」已不存在`);
      return;
    }
    setSelectedNode(prevNode);
    setDrawerTab(targetItem.tab);
    populateDrawerForm(prevNode);
  };

  const drillToNode = (target: NodeTableRow) => {
    if (!target) return;
    if (selectedNode?.id === target.id) {
      setDrawerTab('info');
      setDrawerOpen(true);
      return;
    }
    const existingIdx = drawerHistory.findIndex((item) => item.nodeId === target.id);
    if (existingIdx >= 0) {
      const nextHistory = drawerHistory.slice(0, existingIdx);
      setDrawerHistory(nextHistory);
    } else if (drawerOpen && selectedNode) {
      setDrawerHistory((prev) => [
        ...prev,
        {
          nodeId: selectedNode.id,
          nodeName: selectedNode.name,
          nodeLabel: selectedNode.label,
          tab: drawerTab,
        },
      ]);
    }
    setSelectedNode(target);
    setDrawerTab('info');
    populateDrawerForm(target);
    setDrawerOpen(true);
  };

  const saveDrawerNode = async () => {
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
      const wasPending = selectedNode.status === 'pending';
      const parentEntry = drawerHistory.length > 0 ? drawerHistory[drawerHistory.length - 1] : null;
      const nextHistory = parentEntry ? drawerHistory.slice(0, -1) : [];

      await updateKgNode(selectedNode.id, {
        name: values.name,
        label: values.label,
        code: values.code,
        properties: propsMap,
        ...(wasPending ? { status: 'active' } : {}),
      });

      const baseMsg = wasPending ? '已保存并确认' : '保存成功';
      if (parentEntry) {
        const freshNodes = await fetchData();
        const parentNode = (freshNodes || allNodes).find((n) => n.id === parentEntry.nodeId);
        setDrawerHistory(nextHistory);
        if (parentNode) {
          setSelectedNode(parentNode);
          setDrawerTab(parentEntry.tab);
          populateDrawerForm(parentNode);
          message.success(`${baseMsg}，已返回「${parentNode.name}」`);
        } else {
          message.success(baseMsg);
          closeNodeDrawer();
        }
      } else {
        message.success(baseMsg);
        closeNodeDrawer();
        await fetchData();
      }
    } catch (err: any) {
      if (!err?.errorFields) message.error(`保存失败：${errorText(err)}`);
    } finally {
      setSavingDrawer(false);
    }
  };

  const handleAdoptConflict = async (
    propKey: string,
    val: string,
    sourceDocId: string,
    sourceLabel: string,
  ) => {
    if (!selectedNode || adoptingConflictKey) return;
    const actionKey = `${propKey}::${sourceDocId}`;
    setAdoptingConflictKey(actionKey);
    try {
      const formVals = drawerForm.getFieldsValue();
      const currPropsList: { key?: string; value?: string }[] = Array.isArray(formVals.properties)
        ? formVals.properties
        : Object.entries(selectedNode.properties || {}).map(([key, value]) => ({ key, value: String(value ?? '') }));
      const nextList = [...currPropsList];
      const idx = nextList.findIndex((item) => item?.key === propKey);
      if (idx >= 0) {
        nextList[idx] = { ...nextList[idx], value: val };
      } else {
        nextList.push({ key: propKey, value: val });
      }

      const propsMap: Record<string, string> = {};
      nextList.forEach((p) => {
        if (p && p.key && p.key.trim()) {
          propsMap[p.key.trim()] = p.value ?? '';
        }
      });
      const resolvedName = String(formVals.name ?? selectedNode.name ?? '').trim() || selectedNode.name;
      const resolvedLabel = String(formVals.label ?? selectedNode.label ?? '').trim() || selectedNode.label;
      const resolvedCode =
        formVals.code !== undefined
          ? formVals.code
          : (String(selectedNode.dict_term_code || '').trim() || String(selectedNode.properties?.code || '') || '');

      await updateKgNode(selectedNode.id, {
        name: resolvedName,
        label: resolvedLabel,
        code: resolvedCode,
        properties: propsMap,
        resolved_conflict_keys: [propKey],
        ...(sourceDocId ? { adopted_property_sources: { [propKey]: sourceDocId } } : {}),
      });
      drawerForm.setFieldsValue({ properties: nextList });
      const displayProp = propLabelMap[propKey] || propKey;
      message.success(`已采纳「${sourceLabel}」的「${displayProp}」并保存`);
      await fetchData();
    } catch (err) {
      message.error(`采纳失败：${errorText(err)}`);
    } finally {
      setAdoptingConflictKey(null);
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
  const relatedNodeEntries = useMemo(
    () => (selectedNode ? buildRelatedNodeEntries(selectedNode.id, currentRelations, allNodes) : []),
    [selectedNode, currentRelations, allNodes],
  );
  const definitionForRelation = (relation: { start_node_id: string; end_node_id: string; relation_type: string }) => {
    const source = allNodes.find((node) => node.id === relation.start_node_id)?.label || '';
    const target = allNodes.find((node) => node.id === relation.end_node_id)?.label || '';
    return relationOptionsFor(source, target).find((definition) => definition.code === relation.relation_type);
  };
  const editingRelation = editingRelId ? currentRelations.find((relation) => relation.id === editingRelId) : undefined;
  const editingRelationFields = editingRelation
    ? buildEditableRelationFields(editingRelation, definitionForRelation(editingRelation)?.properties || [])
    : [];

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
        status: 'active',
      });
      message.success('关联关系已保存');
      setEditingRelId(null);
      await fetchData();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(`更新关系失败：${errorText(err)}`);
    } finally {
      setSavingRelationship(false);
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
        `已补入本地词典「${res.term.name}」：挂码 ${res.matched_nodes} 节点（确认 ${res.activated_nodes}），依据边确认 ${res.activated_relationships}/${res.updated_relationships}`,
      );
      const resolvedId = resolveNode.id;
      setResolveNode(null);
      const freshNodes = await fetchData();
      if (drawerOpen && selectedNode?.id === resolvedId) {
        const refreshed = (freshNodes || []).find((n) => n.id === resolvedId);
        if (refreshed) populateDrawerForm(refreshed);
      }
    } catch (err) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(`补字典失败：${errorText(err)}`);
    } finally {
      setResolveSubmitting(false);
    }
  };

  // ── AI 审核（属性 + 关联节点 + 关系）& 待处理项批量 AI 预审 ────────────────

  const buildSingleNodeAiMeta = (node: NodeTableRow) => {
    const nodeRels = relationsByNodeId[node.id] || [];
    const relTypeMap = new Map<string, string>();
    nodeRels.forEach((r: any) => {
      const code = String(r.relation_type || '').trim();
      const name = String(r.relation_name || code).trim();
      if (code && !relTypeMap.has(code)) relTypeMap.set(code, name);
    });
    const relEntries = buildRelatedNodeEntries(node.id, nodeRels, allNodes);
    return {
      relationTypeOptions: [...relTypeMap.entries()].map(([value, label]) => ({ value, label })),
      relatedNodes: toRelatedReviewableNodes(relEntries, docMap, labelToNameMap),
    };
  };

  const showAiScope = (
    nodesToReview: ReviewableNode[],
    title?: string,
    extra?: Omit<NodeReviewScope, 'title' | 'nodes'>,
  ) => {
    if (!nodesToReview.length) return;
    setAiReviewScope({
      title,
      ...extra,
      nodes: nodesToReview.map((node) => ({
        ...node,
        documentName: node.doc_id ? docMap[node.doc_id]?.filename : undefined,
      })),
    });
  };

  const handleInspectNodeFromAi = (node: ReviewableNode) => {
    const target = allNodes.find((n) => n.id === node.id);
    setAiReviewScope(undefined);
    if (!target) {
      message.warning('未找到该节点，请刷新列表后重试');
      return;
    }
    if (drawerOpen) {
      drillToNode(target);
    } else {
      openNodeDrawer(target);
    }
  };

  const handleFillFormProperties = (node: ReviewableNode, patches: PropertyPatchItem[]) => {
    if (!patches.length) return;
    const target = allNodes.find((n) => n.id === node.id) || (selectedNode?.id === node.id ? selectedNode : null);
    if (!target) return;

    const isCurrentOpenNode = drawerOpen && selectedNode && selectedNode.id === target.id;
    const baseProps: { key?: string; value?: string }[] = isCurrentOpenNode
      ? (drawerForm.getFieldValue('properties') || [])
      : Object.entries(target.properties || {}).map(([key, value]) => ({ key, value: String(value ?? '') }));
    const next = [...baseProps];
    for (const p of patches) {
      const idx = next.findIndex((item) => item?.key === p.key);
      if (p.action === 'clear') {
        if (idx >= 0) next.splice(idx, 1);
      } else if (idx >= 0) {
        next[idx] = { ...next[idx], value: p.value };
      } else {
        next.push({ key: p.key, value: p.value });
      }
    }

    if (isCurrentOpenNode) {
      drawerForm.setFieldsValue({ properties: next });
      setDrawerTab('info');
    } else {
      if (drawerOpen) {
        drillToNode(target);
      } else {
        openNodeDrawer(target);
      }
      drawerForm.setFieldsValue({ properties: next });
    }
    setAiReviewScope(undefined);
    message.success(`已回填 ${patches.length} 项属性到「${target.name}」表单，核对后请点「保存」`);
  };

  const handleSaveNodeProperties = async (node: ReviewableNode, patches: PropertyPatchItem[]) => {
    if (!patches.length) return;
    const target = allNodes.find((n) => n.id === node.id) || (selectedNode?.id === node.id ? selectedNode : null);
    if (!target) return;
    const mergedProps: Record<string, string> = {};
    Object.entries(target.properties || {}).forEach(([k, v]) => {
      if (k.trim()) mergedProps[k.trim()] = String(v ?? '');
    });
    for (const p of patches) {
      if (p.action === 'clear') {
        delete mergedProps[p.key];
      } else {
        mergedProps[p.key] = p.value;
      }
    }
    try {
      await updateKgNode(target.id, {
        name: target.name,
        label: target.label,
        code: String(target.dict_term_code || '').trim() || String(target.properties?.code || '') || '',
        properties: mergedProps,
        ...(target.status === 'pending' ? { status: 'active' } : {}),
      });
      if (selectedNode && selectedNode.id === target.id) {
        drawerForm.setFieldsValue({
          properties: Object.entries(mergedProps).map(([key, value]) => ({ key, value })),
        });
      }
      message.success(`已采纳并保存 ${patches.length} 项属性修改`);
      await fetchData();
    } catch (err) {
      message.error(`保存属性失败：${errorText(err)}`);
    }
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
    const verb = action === 'approve' ? '确认' : '拒绝';
    Modal.confirm({
      title: `确认按 AI 预审建议批量${verb}？`,
      content: `将处理所选文档中 AI 建议${verb}的问题节点与关系。`,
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
      message.loading({ content: '正在同步图谱节点、关系及依据标准/规则到 CDSS 业务库…', key: 'kg_biz_sync', duration: 0 });
      const res = await syncGraphToBusiness(
        nodeIds
          ? { node_ids: nodeIds, include_pending: true, include_rules: true }
          : { include_pending: true, include_rules: true },
      );
      setBizSyncResult(res);
      message.destroy('kg_biz_sync');
      const parts = [
        `节点 +${res.inserted_nodes}/${res.updated_nodes}`,
        `关系 +${res.inserted_relationships}/${res.updated_relationships}`,
      ];
      if (res.standards_sync && res.standards_sync.total > 0) {
        parts.push(`标准 ${res.standards_sync.total}`);
      }
      if (res.rules_sync && res.rules_sync.total > 0) {
        parts.push(`规则 ${res.rules_sync.total}`);
      }
      message.success(`同步完成：${parts.join('，')}`);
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
              <span>节点 {counts.all} · 关系 {relations.length}</span>
              {counts.pending > 0 && (
                <Tooltip title="抽取时标记了缺字典码、缺原文等问题的条目；点击筛选查看，点「同步」可直接确认推送">
                  <span
                    className="tpl-meta-item"
                    style={{ color: '#b45309', cursor: 'pointer', fontWeight: 500 }}
                    onClick={() =>
                      setFilters((prev) => {
                        const enteringPending = prev.status !== 'pending';
                        return {
                          ...prev,
                          status: enteringPending ? 'pending' : 'all',
                          nodeType: enteringPending ? undefined : DEFAULT_FILTERS.nodeType,
                        };
                      })
                    }
                  >
                    <span className="tpl-dot tpl-dot-warn" />
                    <span>有问题 {counts.pending}</span>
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
                onClick={() =>
                  selectedNodes.length === 1
                    ? showAiScope(selectedNodes, undefined, buildSingleNodeAiMeta(selectedNodes[0]))
                    : showAiScope(selectedNodes, '已选图谱节点')
                }
              >
                AI 核对 ({selectedNodes.length})
              </Button>
            )}
            <Tooltip title="同步即确认：直接同步节点、关系以及对应病种的依据标准与组合规则到 CDSS 业务库">
              <Button
                type="primary"
                icon={<CloudUploadOutlined />}
                loading={bizSyncing}
                disabled={counts.all === 0}
                onClick={handleToolbarSync}
              >
                {selectedNodes.length > 0
                  ? `同步已选 (${selectedNodes.length})`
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
                    { key: 'approve', label: '采纳 AI 建议确认', onClick: () => applyPendingAiVerdict('approve') },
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

      {/* 统一节点审核 / 编辑 / 同步抽屉 */}
      <NodeReviewDrawer
        drawerOpen={drawerOpen}
        onCloseDrawer={closeNodeDrawer}
        selectedNode={selectedNode}
        overviewOnly={false}
        drawerTab={drawerTab}
        setDrawerTab={setDrawerTab}
        drawerHistory={drawerHistory}
        onNavigateBack={navigateDrawerBack}
        onDrillNode={drillToNode}
        relatedNodeEntries={relatedNodeEntries}
        diseaseNodeId={diseaseNodeId}
        savingDrawer={savingDrawer}
        handleSave={() => void saveDrawerNode()}
        onSyncNode={(nodeId) => void executeSync([nodeId])}
        syncingNode={bizSyncing}
        onAiVerify={(node, tab, autoStart) => {
          showAiScope([node], undefined, {
            ...buildSingleNodeAiMeta(node as NodeTableRow),
            initialTab: tab || 'properties',
            autoStart: Boolean(autoStart),
          });
        }}
        onAiReviewRelatedNodes={(node, opts) => {
          showAiScope([node], undefined, {
            ...buildSingleNodeAiMeta(node as NodeTableRow),
            initialTab: 'related_nodes',
            initialRelatedScope: opts.scope,
            initialRelatedLabel: opts.labelFilter,
            targetRelatedNodeIds: opts.targetNodeIds,
            relatedScopeLabel: opts.scopeLabel,
            autoStart: true,
          });
        }}
        onAiReviewSingleRelatedNode={(node) => {
          showAiScope([node], undefined, {
            ...buildSingleNodeAiMeta(node),
            initialTab: 'properties',
            autoStart: true,
          });
        }}
        onAiReviewRelations={(node, opts) => {
          showAiScope([node], undefined, {
            ...buildSingleNodeAiMeta(node as NodeTableRow),
            initialTab: 'relations',
            initialRelScope: opts.scope,
            targetRelIds: opts.targetRelIds,
            relScopeLabel: opts.relScopeLabel,
            relationTypeOptions: opts.relationTypeOptions,
            autoStart: true,
          });
        }}
        onAiReviewSingleRelation={(node, rel) => {
          const other = rel.start_node_id === node.id ? rel.end_node_name : rel.start_node_name;
          showAiScope([node], undefined, {
            ...buildSingleNodeAiMeta(node as NodeTableRow),
            initialTab: 'relations',
            initialRelScope: 'selected',
            targetRelIds: [rel.id],
            relScopeLabel: `单条关系：${other || rel.relation_name}`,
            autoStart: true,
          });
        }}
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
        handleDeleteRelationship={(rel) => void handleDeleteRelationship(rel)}
        savingRelationship={savingRelationship}
        handleAddRelationship={() => void handleAddRelationship()}
        diseaseKnowledge={diseaseKnowledge}
        diseaseKnowledgeError={diseaseKnowledgeError}
        propLabelMap={propLabelMap}
        onAdoptConflict={handleAdoptConflict}
        adoptingConflictKey={adoptingConflictKey}
      />

      {/* 统一 AI 审核弹窗（属性修订对照 + 关联节点批量审核 + 关系批量/单条审核） */}
      <NodeAiReviewDialog
        scope={aiReviewScope}
        onClose={() => setAiReviewScope(undefined)}
        onOpenSource={(node, source) => {
          const docId = source.doc_id || node.doc_id;
          if (!docId) return;
          void openSourceView(
            docId,
            source.chunk_index,
            source.quote,
            source.page_no ?? undefined,
            source.section_title ?? undefined,
          );
        }}
        onOpenRelSource={(args) => {
          if (!args.docId) return;
          void openSourceView(args.docId, args.chunkIndex, args.quote, args.page, args.section);
        }}
        onFillFormProperties={handleFillFormProperties}
        onSaveNodeProperties={handleSaveNodeProperties}
        onRelationsApplied={() => void fetchData()}
        onInspectNode={handleInspectNodeFromAi}
      />

      {/* ExamBasis 一键补本地所见字典弹窗 */}
      <Modal
        title={`补入检查所见本地词典 · ${resolveNode?.name || ''}`}
        open={Boolean(resolveNode)}
        zIndex={1200}
        onCancel={() => setResolveNode(null)}
        onOk={() => void submitResolveExamBasis()}
        confirmLoading={resolveSubmitting}
        okText="写入字典并确认"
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
          <Form.Item label="挂码后自动确认该节点及关联依据边" name="activate" valuePropName="checked">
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
