import { useQueryDraft } from '../../components/QueryBar';
import {
  CheckOutlined,
  CloudUploadOutlined,
  DeploymentUnitOutlined,
  DownOutlined,
  NodeIndexOutlined,
  ReloadOutlined,
  RobotOutlined,
  StopOutlined,
  UndoOutlined,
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
  Spin,
  Switch,
  Tooltip,
  message,
} from 'antd';
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { listDocuments } from '../../api/documents';
import {
  aiReviewPending,
  deleteKgNode,
  deleteKgRelationship,
  getKgNodeDetail,
  getSyncReconcileSummary,
  kgAiAdoptRollback,
  kgReviewBatch,
  kgReviewRestore,
  listDiseaseOverview,
  listExamBasisTerms,
  listKgNodeRelatedNodes,
  listKgNodeRelationships,
  listKgNodesPage,
  listKnowledgeTemplates,
  mergeGraphNodes,
  resolveExamBasisNode,
  resolveKgConflicts,
  syncGraphToBusiness,
  updateKgNode,
  updateKgRelationship,
  type DiseaseOverviewResponse,
  type ExamBasisTerm,
  type GraphSyncResult,
  type KgLabelCount,
  type KgNodeDetailSummary,
  type KgNodeRelationshipItem,
  type KgNodesCounts,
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
  DEFAULT_FILTERS,
  DEFAULT_LABEL_MAP,
  errorText,
  extractIssueTags,
  relationPropertyValues,
  type MergeNodeRow,
} from './graph/constants';
import type { EditablePanoramaRelation } from './graph/DiseasePanoramaWorkspace';
import { FilterToolbar } from './graph/FilterToolbar';
import { EditRelationModal, MergeNodesModal, SyncResultModal } from './graph/GraphModals';
import { InlineNodeReviewDrawer, type InlineNodeReviewTarget } from './graph/InlineNodeReviewDrawer';
import { NodeReviewWorkspace, type ReviewSectionKey } from './graph/NodeReviewWorkspace';
import { adoptedAiPatchKeys, applyNodePropertyPatches, nodeReviewProperties, populateNodeReviewForm } from './graph/nodeReviewForm';
import { SourceViewModal, useSourceView } from './graph/SourceViewModal';
import { buildNodeTableColumns, type NodeTableRow } from './graph/nodeTableColumns';
import { SeqTable } from '../../components/SeqTable';
import type { RelatedReviewableNode } from './graph/relatedNodes';
import { toolbarSyncConfirm } from './graph/toolbarSyncConfirm';
import { useGraphMeta } from './graph/useGraphMeta';
import './graph/panorama.css';

const DiseasePanoramaWorkspace = lazy(() => import('./graph/DiseasePanoramaWorkspace'));

const EMPTY_COUNTS: KgNodesCounts = {
  all: 0,
  active: 0,
  pending: 0,
  synced: 0,
  unsynced: 0,
  relationships: 0,
  rejected: 0,
};

/**
 * 知识图谱：全链路后端真分页 + 全宽分层审核工作台。
 * - 主列表按页查询（GET /kg/nodes），仅拉取当前页节点及统计数；
 * - 点「审核」进入全宽工作台，默认显示待处理问题；
 * - 关联节点与关联关系均走后端分页紧凑表格，支持就地审核、批量合并与 AI 审核。
 */
export function GraphData() {
  const [searchParams] = useSearchParams();
  const linkedDocId = searchParams.get('doc_id') || undefined;
  const linkedStatus = searchParams.get('status') || (searchParams.get('view') === 'pending' ? 'pending' : undefined);

  // ── 静态元数据（文档、图谱模板、对账摘要） ────────────────────────────────
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [reconcileSummary, setReconcileSummary] = useState<SyncReconcileSummary | null>(null);

  // ── 病种全景汇总元数据与画布入口（单一列表，不做多套 Tab） ──────────────
  const [diseaseOverview, setDiseaseOverview] = useState<DiseaseOverviewResponse | null>(null);
  const [panoramaTarget, setPanoramaTarget] = useState<{ diseaseId: string; extraIds?: string[] } | null>(null);
  const panoramaDirtyRef = useRef(false);

  // ── 主列表后端分页状态（默认展示疾病列表，清空类型即可看全库节点） ─────────
  const [filters, setFilters] = useState<typeof DEFAULT_FILTERS>(() => ({
    ...DEFAULT_FILTERS,
    docId: linkedDocId,
    nodeType: ['pending', 'unsynced', 'synced'].includes(linkedStatus || '') ? undefined : DEFAULT_FILTERS.nodeType,
    status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
  }));
  const appliedKeyword = filters.keyword.trim();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE);
  const [listLoading, setListLoading] = useState(false);
  const [loadedListQuery, setLoadedListQuery] = useState('');
  const listQuery = JSON.stringify([filters.status, filters.nodeType, filters.docId, appliedKeyword, filters.aiUncertain]);
  const [pageItems, setPageItems] = useState<NodeTableRow[]>([]);
  const [filteredTotal, setFilteredTotal] = useState(0);
  const [counts, setCounts] = useState<KgNodesCounts>(EMPTY_COUNTS);
  const [labelCounts, setLabelCounts] = useState<KgLabelCount[]>([]);
  const [listRefreshKey, setListRefreshKey] = useState(0);

  // 跨页多选映射
  const [selectedMap, setSelectedMap] = useState<Record<string, NodeTableRow>>({});

  // ── 全宽审核工作台与页内审核抽屉 ─────────────────────────────────
  const [reviewingNodeId, setReviewingNodeId] = useState<string | null>(null);
  const [reviewNode, setReviewNode] = useState<NodeTableRow | null>(null);
  const [reviewSummary, setReviewSummary] = useState<KgNodeDetailSummary | null>(null);
  const [loadedDetailId, setLoadedDetailId] = useState<string | null>(null);
  const [detailErrorId, setDetailErrorId] = useState<string | null>(null);
  const [activeSection, setActiveSection] = useState<ReviewSectionKey>('pending');
  const [inlineReviewTarget, setInlineReviewTarget] = useState<InlineNodeReviewTarget>();
  const [workspaceRefreshKey, setWorkspaceRefreshKey] = useState(0);
  const [savingNode, setSavingNode] = useState(false);
  const [adoptingConflictKey, setAdoptingConflictKey] = useState<string | null>(null);
  const [resolvingNodeConflicts, setResolvingNodeConflicts] = useState(false);
  const [batchResolvingConflicts, setBatchResolvingConflicts] = useState(false);
  const hydratedFormKeyRef = useRef<string>('');

  // 关系编辑弹窗
  const [editingRelation, setEditingRelation] = useState<EditablePanoramaRelation | null>(null);
  const [savingRelationship, setSavingRelationship] = useState(false);

  // AI 审核弹窗 & 批量预审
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

  // 原文查看 & CDSS 同步
  const { sourceView, setSourceView, openSourceView } = useSourceView();
  const [bizSyncing, setBizSyncing] = useState(false);
  const [bizSyncResult, setBizSyncResult] = useState<GraphSyncResult | null>(null);

  const [drawerForm] = Form.useForm();
  const [editRelForm] = Form.useForm();
  const [resolveForm] = Form.useForm();

  // ── URL 筛选参数同步 ─────────────────────────────────────────────────────
  useEffect(() => {
    setFilters({
      ...DEFAULT_FILTERS,
      docId: linkedDocId,
      nodeType: ['pending', 'unsynced', 'synced'].includes(linkedStatus || '') ? undefined : DEFAULT_FILTERS.nodeType,
      status: linkedStatus === 'pending' || linkedStatus === 'synced' || linkedStatus === 'unsynced' ? linkedStatus : 'all',
    });
    setPage(1);
    setSelectedMap({});
  }, [linkedDocId, linkedStatus]);

  const search = useQueryDraft(filters, DEFAULT_FILTERS, next => {
    setFilters({ ...next });
    setPage(1);
    setSelectedMap({});
  });

  // ── 病种多跳全景摘要（给主列表的疾病行补充全景统计 & 未挂靠计数） ─────────
  useEffect(() => {
    const ctrl = new AbortController();
    listDiseaseOverview({}, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setDiseaseOverview(res);
      })
      .catch(() => {});
    return () => ctrl.abort();
  }, [listRefreshKey]);

  // ── 静态元数据加载 ───────────────────────────────────────────────────────
  const fetchMeta = useCallback(async () => {
    try {
      const [docList, tpls, reconcile] = await Promise.all([
        listDocuments(),
        listKnowledgeTemplates('graph'),
        getSyncReconcileSummary().catch(() => null),
      ]);
      setDocs(docList);
      setTemplates(tpls);
      setReconcileSummary(reconcile);
    } catch {
      // 元数据失败不阻断列表展示
    }
  }, []);

  useEffect(() => {
    void fetchMeta();
  }, [fetchMeta]);

  const refreshReconcile = useCallback(() => {
    getSyncReconcileSummary()
      .then((res) => setReconcileSummary(res))
      .catch(() => {});
  }, []);

  // ── 主列表后端分页查询 ───────────────────────────────────────────────────
  useEffect(() => {
    const ctrl = new AbortController();
    setListLoading(true);
    const isUnattached = filters.status === 'unattached';
    listKgNodesPage(
      {
        page,
        page_size: pageSize,
        status: isUnattached ? 'all' : filters.status,
        label: filters.nodeType,
        doc_id: filters.docId,
        keyword: appliedKeyword || undefined,
        ai_verdict: filters.aiUncertain ? 'uncertain' : undefined,
        unattached_only: isUnattached ? true : undefined,
      },
      ctrl.signal,
    )
      .then((res) => {
        if (ctrl.signal.aborted) return;
        const total = res.total || 0;
        setFilteredTotal(total);
        setCounts(res.counts || EMPTY_COUNTS);
        setLabelCounts(res.label_counts || []);
        const lastPage = Math.max(1, Math.ceil(total / pageSize));
        if (page > lastPage) {
          setLoadedListQuery('');
          setPage(lastPage);
          return;
        }
        setPageItems((res.items || []) as NodeTableRow[]);
        setLoadedListQuery(listQuery);
      })
      .catch(() => {
        if (!ctrl.signal.aborted) {
          setLoadedListQuery('');
          message.error('加载图谱节点列表失败');
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setListLoading(false);
      });
    return () => ctrl.abort();
  }, [page, pageSize, filters, appliedKeyword, listRefreshKey, listQuery]);

  const docMap = useMemo(() => Object.fromEntries(docs.map((d) => [d.id, d])), [docs]);
  const { relationOptionsFor, labelToNameMap, nodeTypeOptions, propLabelMap } = useGraphMeta(templates, labelCounts);

  const selectedNodes = useMemo(() => Object.values(selectedMap), [selectedMap]);
  const selectedRowKeys = useMemo(() => Object.keys(selectedMap), [selectedMap]);

  const panoramaActiveRef = useRef(false);
  panoramaActiveRef.current = Boolean(panoramaTarget);

  const bumpAllRefresh = useCallback(() => {
    if (panoramaActiveRef.current) {
      panoramaDirtyRef.current = true;
    } else {
      setListRefreshKey((k) => k + 1);
    }
    setWorkspaceRefreshKey((k) => k + 1);
    refreshReconcile();
  }, [refreshReconcile]);

  // 在全景图谱内操作时仅刷新图谱与对账摘要，避免后台重复请求不可见的主列表；退出图谱时再同步刷新一次列表
  const handlePanoramaChanged = useCallback(() => {
    panoramaDirtyRef.current = true;
    setWorkspaceRefreshKey((k) => k + 1);
    refreshReconcile();
  }, [refreshReconcile]);

  const handleExitPanorama = useCallback(() => {
    setPanoramaTarget(null);
    if (panoramaDirtyRef.current) {
      panoramaDirtyRef.current = false;
      setListRefreshKey((k) => k + 1);
    }
  }, []);

  // ── 工作台单节点详情按需加载 ─────────────────────────────────────────────
  useEffect(() => {
    if (!reviewingNodeId) return;
    const ctrl = new AbortController();
    setDetailErrorId(null);
    getKgNodeDetail(reviewingNodeId, ctrl.signal)
      .then((res) => {
        if (ctrl.signal.aborted) return;
        const fresh = res.node as NodeTableRow;
        setReviewNode(fresh);
        setReviewSummary(res.summary);
        setLoadedDetailId(fresh.id);

        if (hydratedFormKeyRef.current !== fresh.id) {
          populateNodeReviewForm(drawerForm, fresh);
          hydratedFormKeyRef.current = fresh.id;
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setDetailErrorId(reviewingNodeId);
      });
    return () => ctrl.abort();
  }, [reviewingNodeId, workspaceRefreshKey, drawerForm]);

  // ── 工作台进入 / 退出 ─────────────────────────────────────
  const openReviewWorkspace = useCallback(
    (record: NodeTableRow, section: ReviewSectionKey = 'pending') => {
      hydratedFormKeyRef.current = '';
      setInlineReviewTarget(undefined);
      setReviewNode(record);
      setReviewSummary(null);
      setLoadedDetailId(null);
      setActiveSection(section);
      setReviewingNodeId(record.id);
    },
    [],
  );

  const exitReviewWorkspace = useCallback(() => {
    setReviewingNodeId(null);
    setReviewNode(null);
    setReviewSummary(null);
    setLoadedDetailId(null);
    setInlineReviewTarget(undefined);
    hydratedFormKeyRef.current = '';
  }, []);

  const openInlineNodeReview = (id: string, name?: string) => {
    setInlineReviewTarget((current) => current?.id === id ? current : { id, name });
  };

  const handleInlineNodeChanged = (id: string) => {
    if (id === reviewingNodeId) hydratedFormKeyRef.current = '';
    bumpAllRefresh();
  };

  // ── 保存节点 & 采纳多文档属性差异 ────────────────────────────────────────
  // 记住回填到工作台表单的 AI 建议，保存时据此判断哪些字段仍是 AI 建议的原值
  const aiFilledPatchesRef = useRef<Record<string, PropertyPatchItem[]>>({});
  const saveReviewNode = async () => {
    if (!reviewNode || loadedDetailId !== reviewNode.id || savingNode) return;
    try {
      setSavingNode(true);
      const values = await drawerForm.validateFields();
      const wasPending = reviewNode.status === 'pending';
      const properties = nodeReviewProperties(values.properties);
      // 回填后没被人工改动的 AI 建议字段：记 AI 血缘
      const adoptedAiFields = adoptedAiPatchKeys(aiFilledPatchesRef.current[reviewNode.id], properties);

      await updateKgNode(reviewNode.id, {
        name: values.name,
        label: values.label,
        code: values.code,
        properties,
        ...(wasPending ? { status: 'active' } : {}),
        ...(adoptedAiFields.length ? { ai_adopted_fields: adoptedAiFields } : {}),
      });
      delete aiFilledPatchesRef.current[reviewNode.id];

      handleInlineNodeChanged(reviewNode.id);
      message.success(wasPending ? '已保存并确认' : '保存成功');
    } catch (err: any) {
      if (!err?.errorFields) message.error(`保存失败：${errorText(err)}`);
    } finally {
      setSavingNode(false);
    }
  };

  const handleAdoptConflict = async (
    propKey: string,
    val: string,
    sourceDocId: string,
    sourceLabel: string,
  ) => {
    if (!reviewNode || adoptingConflictKey) return;
    const actionKey = `${propKey}::${sourceDocId}`;
    setAdoptingConflictKey(actionKey);
    try {
      const formVals = drawerForm.getFieldsValue();
      const currPropsList: { key?: string; value?: string }[] = Array.isArray(formVals.properties)
        ? formVals.properties
        : Object.entries(reviewNode.properties || {}).map(([key, value]) => ({ key, value: String(value ?? '') }));
      const nextList = [...currPropsList];
      const idx = nextList.findIndex((item) => item?.key === propKey);
      if (idx >= 0) nextList[idx] = { ...nextList[idx], value: val };
      else nextList.push({ key: propKey, value: val });

      const resolvedName = String(formVals.name ?? reviewNode.name ?? '').trim() || reviewNode.name;
      const resolvedLabel = String(formVals.label ?? reviewNode.label ?? '').trim() || reviewNode.label;
      const resolvedCode =
        formVals.code !== undefined
          ? formVals.code
          : (String(reviewNode.dict_term_code || '').trim() || String(reviewNode.properties?.code || '') || '');

      await updateKgNode(reviewNode.id, {
        name: resolvedName,
        label: resolvedLabel,
        code: resolvedCode,
        properties: nodeReviewProperties(nextList),
        resolved_conflict_keys: [propKey],
        ...(sourceDocId ? { adopted_property_sources: { [propKey]: sourceDocId } } : {}),
      });
      drawerForm.setFieldsValue({ properties: nextList });
      message.success(`已采纳「${sourceLabel}」的「${propLabelMap[propKey] || propKey}」并保存`);
      bumpAllRefresh();
    } catch (err) {
      message.error(`采纳失败：${errorText(err)}`);
    } finally {
      setAdoptingConflictKey(null);
    }
  };

  const handleAiResolveNodeConflicts = async () => {
    if (!reviewNode || resolvingNodeConflicts || adoptingConflictKey) return;
    setResolvingNodeConflicts(true);
    try {
      const res = await resolveKgConflicts({ node_ids: [reviewNode.id], force: true });
      if (res.skipped_reason) {
        message.warning(`未执行 AI 融合：${res.skipped_reason}`);
      } else if (res.resolved_properties > 0) {
        const extra = res.unresolved_properties > 0 ? `，另有 ${res.unresolved_properties} 项实质分歧保留供人工确认` : '';
        message.success(`AI 已自动确认 ${res.resolved_properties} 项属性差异${extra}`);
      } else if (res.unresolved_properties > 0) {
        message.info(`AI 判定 ${res.unresolved_properties} 项存在实质医学分歧，已保留理由供人工确认`);
      } else {
        message.info('当前节点没有待消解的多文档属性差异');
      }
      hydratedFormKeyRef.current = '';
      bumpAllRefresh();
    } catch (err) {
      message.error(`AI 融合确认失败：${errorText(err)}`);
    } finally {
      setResolvingNodeConflicts(false);
    }
  };

  const handleBatchResolveConflicts = async () => {
    if (batchResolvingConflicts) return;
    const targetIds = selectedNodes.length > 0 ? selectedNodes.map((n) => n.id) : undefined;
    setBatchResolvingConflicts(true);
    try {
      const res = await resolveKgConflicts({ node_ids: targetIds, force: true });
      if (res.skipped_reason) {
        message.warning(`未执行 AI 消解：${res.skipped_reason}`);
      } else if (res.resolved_properties > 0) {
        const extra = res.unresolved_properties > 0 ? `，另有 ${res.unresolved_properties} 项实质分歧留待人工确认` : '';
        message.success(`已处理 ${res.processed_nodes} 个节点，AI 自动确认 ${res.resolved_properties} 项属性差异${extra}`);
      } else if (res.unresolved_properties > 0) {
        message.info(`已评估 ${res.processed_nodes} 个节点，${res.unresolved_properties} 项存在实质医学分歧，已保留理由供人工确认`);
      } else {
        message.info('当前范围内没有待消解的多文档属性差异');
      }
      bumpAllRefresh();
    } catch (err) {
      message.error(`AI 消解属性差异失败：${errorText(err)}`);
    } finally {
      setBatchResolvingConflicts(false);
    }
  };

  // ── 关系编辑 / 删除 ──────────────────────────────────────────────────────
  const editingRelationFields = useMemo(() => {
    if (!editingRelation) return [];
    const directSource = editingRelation.start_node_label || '';
    const directTarget = editingRelation.end_node_label || '';
    if (directSource && directTarget) {
      const def = relationOptionsFor(directSource, directTarget).find((d) => d.code === editingRelation.relation_type);
      return buildEditableRelationFields(editingRelation, def?.properties || []);
    }
    if (!reviewNode) return buildEditableRelationFields(editingRelation, []);
    const otherLabel = editingRelation.other_node?.label || '';
    const source = editingRelation.direction === 'outbound' ? reviewNode.label : otherLabel;
    const target = editingRelation.direction === 'outbound' ? otherLabel : reviewNode.label;
    const def = relationOptionsFor(source, target).find((d) => d.code === editingRelation.relation_type);
    return buildEditableRelationFields(editingRelation, def?.properties || []);
  }, [editingRelation, reviewNode, relationOptionsFor]);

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
      setEditingRelation(null);
      bumpAllRefresh();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) {
        message.error(`更新关系失败：${errorText(err)}`);
      }
    } finally {
      setSavingRelationship(false);
    }
  };

  const handleDeleteRelationship = async (rel: { id: string }) => {
    try {
      await deleteKgRelationship(rel.id);
      message.success('关系已删除');
      bumpAllRefresh();
    } catch (err) {
      message.error(`删除失败：${errorText(err)}`);
    }
  };

  // ── ExamBasis 一键补本地所见字典 ─────────────────────────────────────────
  const openResolveExamBasis = useCallback(
    (row: NodeTableRow) => {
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
    },
    [resolveForm],
  );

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
      if (reviewingNodeId === resolvedId) {
        hydratedFormKeyRef.current = '';
      }
      bumpAllRefresh();
    } catch (err) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(`补字典失败：${errorText(err)}`);
    } finally {
      setResolveSubmitting(false);
    }
  };

  // ── AI 审核（按需拉取单节点的关联节点列表与关系类型选项） ────────────────
  const openSingleNodeAiReview = useCallback(
    async (
      node: NodeTableRow,
      extra?: Omit<NodeReviewScope, 'title' | 'nodes' | 'relatedNodes' | 'relationTypeOptions'> & {
        relationTypeOptions?: { value: string; label: string }[];
      },
    ) => {
      let relatedNodes: RelatedReviewableNode[] | undefined;
      let relationTypeOptions = extra?.relationTypeOptions || [];
      try {
        const targetIds = extra?.targetRelatedNodeIds;
        const batches = [];
        if (targetIds) {
          for (let index = 0; index < targetIds.length; index += 40) {
            batches.push(targetIds.slice(index, index + 40));
          }
        }
        const [relatedPages, relMetaRes] = await Promise.all([
          Promise.all(batches.map((ids) => (
            listKgNodeRelatedNodes(node.id, { page_size: ids.length, node_ids: ids.join(',') })
          ))),
          extra?.initialTab === 'relations' && relationTypeOptions.length === 0
            ? listKgNodeRelationships(node.id, { page_size: 1 })
            : Promise.resolve(null),
        ]);
        const relatedItems = relatedPages.flatMap((result) => result.items);
        if (targetIds?.length && relatedItems.length !== targetIds.length) {
          message.warning('部分关联节点已变化，请刷新列表后重新发起 AI 审核');
          return;
        }
        relatedNodes = (targetIds ? relatedItems : undefined)?.map((entry) => {
          const n = entry.node as NodeTableRow;
          const lbl = n.label || '';
          const relNames = [...new Set(entry.relations.map((r) => r.relation_name || r.relation_type).filter(Boolean))];
          const hardLabels = extractIssueTags(entry.hard_issue_flags).map((t) => t.label);
          return {
            id: n.id,
            name: n.name,
            doc_id: n.doc_id,
            documentName: n.doc_id ? docMap[n.doc_id]?.filename : undefined,
            label: lbl,
            labelName: labelToNameMap[lbl] || DEFAULT_LABEL_MAP[lbl] || lbl,
            code: entry.code || undefined,
            relationSummary: relNames.slice(0, 3).join(' / '),
            hasIssue: entry.has_hard_issue || entry.conflict_count > 0,
            issueLabels: [
              ...hardLabels,
              ...(entry.conflict_count > 0 ? [`差异 ${entry.conflict_count}`] : []),
            ],
          };
        });
        if (relMetaRes) {
          relationTypeOptions = (relMetaRes.relation_type_counts || []).map((t) => ({
            value: t.code,
            label: t.name,
          }));
        }
      } catch {
        if (extra?.targetRelatedNodeIds?.length) {
          message.error('加载指定关联节点失败，请重试');
          return;
        }
      }

      setAiReviewScope({
        ...extra,
        relatedNodes,
        relationTypeOptions,
        nodes: [
          {
            id: node.id,
            name: node.name,
            doc_id: node.doc_id,
            documentName: node.doc_id ? docMap[node.doc_id]?.filename : undefined,
          },
        ],
      });
    },
    [docMap, labelToNameMap],
  );

  const handleInspectNodeFromAi = (node: ReviewableNode) => {
    setAiReviewScope(undefined);
    openInlineNodeReview(node.id, node.name);
  };

  const handleFillFormProperties = (node: ReviewableNode, patches: PropertyPatchItem[]) => {
    if (!patches.length) return;
    aiFilledPatchesRef.current[node.id] = patches;
    setAiReviewScope(undefined);
    if (reviewingNodeId === node.id && activeSection === 'info' && !inlineReviewTarget) {
      const current = drawerForm.getFieldValue('properties') || [];
      drawerForm.setFieldValue('properties', applyNodePropertyPatches(current, patches));
      message.success(`已回填 ${patches.length} 项属性，请核对后保存`);
      return;
    }
    setInlineReviewTarget({ id: node.id, name: node.name, patches });
  };

  const handleSaveNodeProperties = async (node: ReviewableNode, patches: PropertyPatchItem[]) => {
    if (!patches.length) return;
    try {
      const { node: target } = await getKgNodeDetail(node.id);
      const fields = Object.entries(target.properties || {}).map(([key, value]) => ({ key, value: String(value ?? '') }));
      const mergedProps = nodeReviewProperties(applyNodePropertyPatches(fields, patches));
      await updateKgNode(target.id, {
        name: target.name,
        label: target.label,
        code: String(target.dict_term_code || '').trim() || String(target.properties?.code || '') || '',
        properties: mergedProps,
        ai_adopted_fields: patches.map((p) => p.key),
        ...(target.status === 'pending' ? { status: 'active' } : {}),
      });
      message.success(`已采纳并保存 ${patches.length} 项属性修改`);
      handleInlineNodeChanged(target.id);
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
      if ((res.failed_batches || 0) > 0) {
        message.warning(`有 ${res.failed_batches} 批预审没有得到模型结果，这些条目仍未预审，可以稍后重试`);
      }
      bumpAllRefresh();
    } catch (err) {
      message.error(`AI 预审失败：${errorText(err)}`);
    } finally {
      setAiBatchReviewing(false);
    }
  };

  // verdict 与 action 不同时，是把「存疑」的条目按人的决定批量确认或驳回
  const applyPendingAiVerdict = (
    action: 'approve' | 'reject',
    verdict: 'approve' | 'reject' | 'uncertain' = action,
  ) => {
    if (!filters.docId) {
      message.warning('请先选择「来源文档」后再批量采纳 AI 建议');
      return;
    }
    const verb = action === 'approve' ? '确认' : '驳回';
    const scope = verdict === 'uncertain' ? 'AI 存疑' : 'AI 建议确认';
    Modal.confirm({
      title: `确认批量${verb}${scope}的问题节点与关系？`,
      content: `将处理所选文档中${verdict === 'uncertain' ? 'AI 判断为存疑' : 'AI 建议确认'}的条目。`,
      okText: `确认${verb}`,
      okButtonProps: action === 'reject' ? { danger: true } : undefined,
      onOk: async () => {
        const res = await kgReviewBatch({ action, doc_id: filters.docId, only_ai_verdict: verdict });
        message.success(`已${verb}：节点 ${res.nodes}，关系 ${res.relationships}`);
        bumpAllRefresh();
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
        bumpAllRefresh();
      },
    });
  };

  // ── 批量人审：只作用于选中的待确认条目；被驳回的可以在「已驳回」视图里撤销 ──
  const reviewSelected = (action: 'approve' | 'reject') => {
    const ids = selectedRowKeys.filter((id) => selectedMap[id]?.status === 'pending');
    if (!ids.length) {
      message.warning('选中的条目里没有待确认的节点');
      return;
    }
    const run = async () => {
      const res = await kgReviewBatch({ action, node_ids: ids });
      message.success(action === 'approve' ? `已确认 ${res.nodes} 个节点` : `已驳回 ${res.nodes} 个节点`);
      setSelectedMap({});
      bumpAllRefresh();
    };
    if (action === 'approve') {
      void run();
      return;
    }
    Modal.confirm({
      title: `驳回选中的 ${ids.length} 个节点？`,
      content: '驳回后不再出现在实例列表，依赖它们的标准和规则退回待审；之后可以在「已驳回」里恢复。',
      okText: '驳回',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: run,
    });
  };

  const restoreSelected = async () => {
    const ids = selectedRowKeys.filter((id) => selectedMap[id]?.status === 'rejected');
    if (!ids.length) return;
    const res = await kgReviewRestore({ node_ids: ids });
    const unattached = res.unattached?.length || 0;
    message.success(
      unattached
        ? `已恢复 ${res.activated_nodes} 个，${unattached} 个还没有生效的挂靠关系，留在「待处理」里`
        : `已恢复 ${res.activated_nodes} 个节点`,
    );
    setSelectedMap({});
    bumpAllRefresh();
  };

  // ── 同步到 CDSS / 合并 / 删除 ────────────────────────────────────────────
  const executeSync = useCallback(
    async (nodeIds?: string[]) => {
      setBizSyncing(true);
      try {
        message.loading({ content: '正在同步图谱节点、关系及依据标准/规则到 CDSS 业务库…', key: 'kg_biz_sync', duration: 0 });
        const res = await syncGraphToBusiness({ node_ids: nodeIds, include_pending: false, include_rules: true });
        setBizSyncResult(res);
        message.destroy('kg_biz_sync');
        const parts = [
          `节点 +${res.inserted_nodes}/${res.updated_nodes}`,
          `关系 +${res.inserted_relationships}/${res.updated_relationships}`,
        ];
        if (res.standards_sync && res.standards_sync.total > 0) parts.push(`标准 ${res.standards_sync.total}`);
        if (res.rules_sync && res.rules_sync.total > 0) parts.push(`规则 ${res.rules_sync.total}`);
        if (res.failed?.length || res.standards_sync?.failed?.length || res.rules_sync?.failed?.length) {
          message.warning('部分数据同步失败，请查看同步明细');
        } else if (!res.total_nodes && !res.total_relationships) {
          message.info('没有符合条件的已生效数据，请核对审核状态和证据');
        } else {
          message.success(`业务库写入完成，CDSS 消费待核实，${parts.join('，')}`);
        }
        setSelectedMap({});
        bumpAllRefresh();
      } catch (err) {
        message.destroy('kg_biz_sync');
        message.error(`同步失败：${errorText(err)}`);
      } finally {
        setBizSyncing(false);
      }
    },
    [bumpAllRefresh],
  );

  const executeSyncFiltered = async () => {
    try {
      const ids = new Set<string>();
      const pageSize = 200;
      for (let page = 1; ; page += 1) {
        const isUnattached = filters.status === 'unattached';
        const response = await listKgNodesPage({
          page,
          page_size: pageSize,
          status: isUnattached ? 'all' : filters.status,
          label: filters.nodeType,
          doc_id: filters.docId,
          keyword: appliedKeyword || undefined,
          ai_verdict: filters.aiUncertain ? 'uncertain' : undefined,
          unattached_only: isUnattached ? true : undefined,
          include_summary: false,
        });
        response.items.forEach((item) => ids.add(item.id));
        if (!response.items.length || page * pageSize >= response.total) break;
      }
      if (!ids.size || ids.size !== filteredTotal) {
        message.warning('筛选结果数量已变化，请重新确认同步范围');
        setListRefreshKey((key) => key + 1);
        return;
      }
      await executeSync([...ids]);
    } catch (err) {
      message.error(`读取同步范围失败：${errorText(err)}`);
    }
  };

  const hasSyncFilters = Boolean(filters.nodeType || filters.docId || filters.status !== 'all' || appliedKeyword);
  const syncRangeReady = loadedListQuery === listQuery && !search.dirty && !listLoading;
  const handleToolbarSync = () =>
    toolbarSyncConfirm({
      selectedNodes,
      filteredTotal,
      hasFilters: hasSyncFilters,
      allTotal: counts.all,
      executeSync,
      executeSyncFiltered,
    });

  const openMergeWithCandidates = useCallback((candidates: MergeNodeRow[]) => {
    const labels = new Set(candidates.map((n) => n.label));
    if (candidates.length < 2) {
      message.warning('请先勾选至少 2 个要合并的节点');
      return;
    }
    if (labels.size > 1) {
      message.warning('只能合并同类型节点（当前勾选包含多种类型）');
      return;
    }
    setMergeCandidates(candidates);
    setMergeTargetId('');
    setMergeAlsoSynonym(true);
  }, []);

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
      setSelectedMap((prev) => {
        const next = { ...prev };
        mergedIds.forEach((id) => delete next[id]);
        return next;
      });
      bumpAllRefresh();
    } catch (err) {
      message.error(`合并失败（已完成 ${ok}/${sources.length}）：${errorText(err)}`);
      bumpAllRefresh();
    } finally {
      setMerging(false);
    }
  };

  const handleDeleteNode = useCallback(
    async (node: NodeTableRow) => {
      try {
        const result = await deleteKgNode(node.id);
        message.success(`节点「${node.name}」已删除（清理 ${result.deleted_kg_relationships} 条关联关系）`);
        setSelectedMap((prev) => {
          const next = { ...prev };
          delete next[node.id];
          return next;
        });
        bumpAllRefresh();
      } catch (err) {
        message.error(`删除失败：${errorText(err)}`);
      }
    },
    [bumpAllRefresh],
  );

  const diseaseStatsMap = useMemo(
    () => Object.fromEntries((diseaseOverview?.items || []).map((item) => [item.id, item.stats])),
    [diseaseOverview],
  );

  const selectedDiseaseNodes = useMemo(
    () => selectedNodes.filter((n) => String(n.label || '').toLowerCase() === 'disease'),
    [selectedNodes],
  );

  const columns = useMemo(
    () =>
      buildNodeTableColumns({
        labelToNameMap,
        docMap,
        diseaseStatsMap,
        openSourceView,
        openNodeDrawer: openReviewWorkspace,
        openPanorama: (row) => setPanoramaTarget({ diseaseId: row.id }),
        openResolveExamBasis,
        executeSync,
        handleDeleteNode,
      }),
    [labelToNameMap, docMap, diseaseStatsMap, openSourceView, openReviewWorkspace, openResolveExamBasis, executeSync, handleDeleteNode],
  );

  const codedRate = reconcileSummary?.dict_coverage?.coded_rate;
  const outdatedSync = reconcileSummary?.nodes?.outdated_sync ?? 0;
  const unattachedCount = diseaseOverview?.summary.unattached_count ?? 0;
  const toolbarCounts = useMemo(() => ({ ...counts, unattached: unattachedCount }), [counts, unattachedCount]);

  return (
    <>
      {reviewingNodeId ? (
        <NodeReviewWorkspace
          selectedNode={reviewNode}
          summary={reviewSummary}
          detailFailed={detailErrorId === reviewingNodeId}
          detailReady={loadedDetailId === reviewingNodeId}
          onRetryDetail={() => {
            setDetailErrorId(null);
            setWorkspaceRefreshKey((key) => key + 1);
          }}
          activeSection={activeSection}
          setActiveSection={setActiveSection}
          refreshKey={workspaceRefreshKey}
          onExitToList={exitReviewWorkspace}
          onReviewNode={openInlineNodeReview}
          onReviewNodeIssue={(issue) => {
            setInlineReviewTarget({
              id: issue.target_id,
              name: issue.name,
              propertyKey: issue.property_key,
              focusCode: issue.issues.some((code) => code === 'missing_standard_code' || code === 'basis_no_dict_code'),
            });
          }}
          onRulesChanged={bumpAllRefresh}
          onMergeNodes={openMergeWithCandidates}
          savingNode={savingNode}
          handleSave={() => void saveReviewNode()}
          onSyncNode={(nodeId) => executeSync([nodeId])}
          syncingNode={bizSyncing}
          onAiVerify={(node) => {
            void openSingleNodeAiReview(node, { initialTab: 'properties', autoStart: true });
          }}
          onAiReviewRelatedNodes={(node, opts) => {
            void openSingleNodeAiReview(node, {
              initialTab: 'related_nodes',
              initialRelatedScope: 'selected',
              targetRelatedNodeIds: opts.targetNodeIds,
              relatedScopeLabel: opts.scopeLabel,
              autoStart: true,
            });
          }}
          onAiReviewSingleRelatedNode={(node) => {
            void openSingleNodeAiReview(node, {
              initialTab: 'properties',
              autoStart: true,
            });
          }}
          onAiReviewRelations={(node, opts) => {
            void openSingleNodeAiReview(node, {
              initialTab: 'relations',
              initialRelScope: 'selected',
              targetRelIds: opts.targetRelIds,
              relScopeLabel: opts.relScopeLabel,
              relationTypeOptions: opts.relationTypeOptions,
              autoStart: true,
            });
          }}
          onAiReviewSingleRelation={(node, rel) => {
            const other = rel.other_node?.name || (rel.direction === 'outbound' ? rel.end_node_name : rel.start_node_name);
            void openSingleNodeAiReview(node, {
              initialTab: 'relations',
              initialRelScope: 'selected',
              targetRelIds: [rel.id],
              relScopeLabel: `单条关系：${other || rel.relation_display_name}`,
              autoStart: true,
            });
          }}
          onResolveExamBasis={openResolveExamBasis}
          onEditRelation={setEditingRelation}
          onDeleteRelationship={(rel) => void handleDeleteRelationship(rel)}
          onRelationshipCreated={() => bumpAllRefresh()}
          drawerForm={drawerForm}
          nodeTypeOptions={nodeTypeOptions}
          docMap={docMap}
          labelToNameMap={labelToNameMap}
          propLabelMap={propLabelMap}
          relationOptionsFor={relationOptionsFor}
          openSourceView={openSourceView}
          onAdoptConflict={handleAdoptConflict}
          adoptingConflictKey={adoptingConflictKey}
          onAiResolveConflicts={handleAiResolveNodeConflicts}
          resolvingConflicts={resolvingNodeConflicts}
        />
      ) : panoramaTarget ? (
        <Suspense
          fallback={
            <div className="pano-page" style={{ alignItems: 'center', justifyContent: 'center' }}>
              <Spin size="large" tip="正在加载全景图谱工作台…" />
            </div>
          }
        >
          <DiseasePanoramaWorkspace
            diseaseId={panoramaTarget.diseaseId}
            initialExtraIds={panoramaTarget.extraIds}
            refreshKey={workspaceRefreshKey}
            labelToNameMap={labelToNameMap}
            propLabelMap={propLabelMap}
            relationOptionsFor={relationOptionsFor}
            syncing={bizSyncing}
            onExit={handleExitPanorama}
            onChanged={handlePanoramaChanged}
            onSyncNodes={executeSync}
            onEditNodeDrawer={(node) => openInlineNodeReview(node.id, node.name)}
            onOpenClassicWorkspace={(node) => {
              openReviewWorkspace(node);
            }}
            onResolveExamBasis={openResolveExamBasis}
            onEditRelation={setEditingRelation}
            onAiReviewNodes={(nodes) => {
              if (nodes.length === 1) {
                void openSingleNodeAiReview(nodes[0] as unknown as NodeTableRow, { initialTab: 'properties', autoStart: true });
              } else {
                setAiReviewScope({
                  title: '已选图谱节点',
                  nodes: nodes.map((n) => ({
                    id: n.id,
                    name: n.name,
                    doc_id: n.doc_id,
                    documentName: n.doc_id ? docMap[n.doc_id]?.filename : undefined,
                  })),
                });
              }
            }}
            onAiReviewRelation={(centerNode, rel) => {
              const other = rel.other_node?.name || rel.end_node_name;
              void openSingleNodeAiReview(centerNode, {
                initialTab: 'relations',
                initialRelScope: 'selected',
                targetRelIds: [rel.id],
                relScopeLabel: `单条关系：${other || rel.relation_display_name}`,
                autoStart: true,
              });
            }}
            onMergeNodes={openMergeWithCandidates}
            onOpenSourceView={openSourceView}
          />
        </Suspense>
      ) : (
        <div className="tpl-main node-list">
          <div className="tpl-main-header">
            <div style={{ minWidth: 0 }}>
              <h2 className="tpl-main-title">知识图谱</h2>
              <div className="tpl-meta-row">
                <span>节点 {counts.all} · 关系 {counts.relationships}</span>
                {counts.pending > 0 && (
                  <Tooltip title="抽取时标记了缺字典码、缺原文等问题的条目；点击筛选查看，可以批量确认或驳回">
                    <span
                      className="tpl-meta-item"
                      style={{ color: '#b45309', cursor: 'pointer', fontWeight: 500 }}
                      onClick={() => {
                        setSelectedMap({});
                        setFilters((prev) => {
                          const enteringPending = prev.status !== 'pending';
                          return {
                            ...prev,
                            status: enteringPending ? 'pending' : 'all',
                            nodeType: enteringPending ? undefined : DEFAULT_FILTERS.nodeType,
                            aiUncertain: false,
                          };
                        });
                        setPage(1);
                      }}
                    >
                      <span className="tpl-dot tpl-dot-warn" />
                      <span>待处理 {counts.pending}</span>
                    </span>
                  </Tooltip>
                )}
                {unattachedCount > 0 && (
                  <Tooltip title="未连接到任何病种的游离节点；点击直接筛选查看">
                    <span
                      className="tpl-meta-item"
                      style={{ color: '#64748b', cursor: 'pointer' }}
                      onClick={() => {
                        setSelectedMap({});
                        setFilters((prev) => {
                          const entering = prev.status !== 'unattached';
                          return {
                            ...prev,
                            status: entering ? 'unattached' : 'all',
                            nodeType: entering ? undefined : DEFAULT_FILTERS.nodeType,
                            aiUncertain: false,
                          };
                        });
                        setPage(1);
                      }}
                    >
                      <span>未挂靠 {unattachedCount}</span>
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
                {reconcileSummary && (
                  <Tooltip title={`全库已入图关系中有 ${reconcileSummary.relationships.evidence_blocked ?? 0} 条因证据待核未计入，其中 ${reconcileSummary.relationships.blocked_synced ?? 0} 条已有历史同步记录。`}>
                    <span>全库关系待同步 {reconcileSummary.relationships.pending_sync}</span>
                  </Tooltip>
                )}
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
              <Button icon={<ReloadOutlined />} loading={listLoading} onClick={() => bumpAllRefresh()}>
                刷新
              </Button>
              {(counts.conflicts || 0) > 0 && filters.status !== 'rejected' && (
                <Tooltip title="由 AI 按内容合理性、完整性与指南时效性自动仲裁融合多文档属性差异；实质医学冲突保留给人工">
                  <Button
                    icon={<RobotOutlined />}
                    loading={batchResolvingConflicts}
                    onClick={() => void handleBatchResolveConflicts()}
                  >
                    AI 消解差异 ({counts.conflicts})
                  </Button>
                </Tooltip>
              )}
              {selectedDiseaseNodes.length >= 2 && selectedDiseaseNodes.length === selectedNodes.length && (
                <Button
                  type="primary"
                  ghost
                  icon={<DeploymentUnitOutlined />}
                  onClick={() =>
                    setPanoramaTarget({
                      diseaseId: selectedDiseaseNodes[0].id,
                      extraIds: selectedDiseaseNodes.slice(1).map((n) => n.id),
                    })
                  }
                >
                  联合图谱 ({selectedDiseaseNodes.length})
                </Button>
              )}
              {selectedNodes.length >= 2 && (
                <Button icon={<NodeIndexOutlined />} onClick={() => openMergeWithCandidates(selectedNodes)}>
                  合并 ({selectedNodes.length})
                </Button>
              )}
              {selectedNodes.length > 0 && (
                <Button
                  icon={<RobotOutlined />}
                  onClick={() => {
                    if (selectedNodes.length === 1) {
                      void openSingleNodeAiReview(selectedNodes[0]);
                    } else {
                      setAiReviewScope({
                        title: '已选图谱节点',
                        nodes: selectedNodes.map((node) => ({
                          id: node.id,
                          name: node.name,
                          doc_id: node.doc_id,
                          documentName: node.doc_id ? docMap[node.doc_id]?.filename : undefined,
                        })),
                      });
                    }
                  }}
                >
                  AI 核对 ({selectedNodes.length})
                </Button>
              )}
              {filters.status === 'pending' && selectedNodes.length > 0 && (
                <>
                  <Button icon={<CheckOutlined />} onClick={() => reviewSelected('approve')}>
                    确认已选 ({selectedNodes.length})
                  </Button>
                  <Button danger icon={<StopOutlined />} onClick={() => reviewSelected('reject')}>
                    驳回已选 ({selectedNodes.length})
                  </Button>
                </>
              )}
              {filters.status === 'rejected' && selectedNodes.length > 0 && (
                <Button icon={<UndoOutlined />} onClick={() => void restoreSelected()}>
                  撤销驳回 ({selectedNodes.length})
                </Button>
              )}
              <Button href="/hcm-lab?page=publish&mode=graph">预研 · HCM 图谱演练</Button>
              <Tooltip title={filters.status === 'rejected'
                ? '已驳回的条目不能同步；先撤销驳回'
                : '仅同步已生效且通过校验的数据，待审项保留原状态'}>
                <Button
                  type="primary"
                  icon={<CloudUploadOutlined />}
                  loading={bizSyncing}
                  disabled={search.dirty || counts.all === 0 || filters.status === 'rejected' || (selectedNodes.length === 0 && !syncRangeReady)}
                  onClick={handleToolbarSync}
                >
                  {selectedNodes.length > 0
                    ? `同步已选 (${selectedNodes.length})`
                    : hasSyncFilters ? `同步筛选结果 (${syncRangeReady ? filteredTotal : '…'})` : '全量同步到 CDSS'}
                </Button>
              </Tooltip>
            </Space>
          </div>

          <FilterToolbar
            docs={docs}
            filters={search.draft}
            onChange={search.update}
            actions={search.bar}
            loading={listLoading}
            nodeTypeOptions={nodeTypeOptions}
            counts={toolbarCounts}
            filteredCount={filteredTotal}
            selectedCount={selectedRowKeys.length}
            extraRight={
              !search.dirty && filters.status === 'pending' && counts.pending > 0 ? (
                <Dropdown
                  trigger={['click']}
                  menu={{
                    items: [
                      { key: 'run', label: '按所选文档 AI 批量预审', onClick: () => void runPendingAiPrecheck() },
                      { key: 'approve', label: '采纳 AI 建议确认', onClick: () => applyPendingAiVerdict('approve') },
                      { key: 'reject', label: '采纳 AI 建议拒绝', danger: true, onClick: () => applyPendingAiVerdict('reject') },
                      { key: 'uncertain-approve', label: 'AI 存疑的批量确认', onClick: () => applyPendingAiVerdict('approve', 'uncertain') },
                      { key: 'uncertain-reject', label: 'AI 存疑的批量驳回', danger: true, onClick: () => applyPendingAiVerdict('reject', 'uncertain') },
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
            <SeqTable<NodeTableRow>
              scroll={{ x: 980, y: 1 }}
              className="fill-table"
              size="middle"
              tableLayout="fixed"
              rowKey="id"
              loading={listLoading}
              columns={columns}
              dataSource={pageItems}
              rowSelection={{
                selectedRowKeys,
                preserveSelectedRowKeys: true,
                onChange: (keys, rows) => {
                  setSelectedMap((prev) => {
                    const next: Record<string, NodeTableRow> = {};
                    const rowById = new Map(rows.filter(Boolean).map((r) => [r.id, r]));
                    for (const k of keys) {
                      const id = String(k);
                      const row = rowById.get(id) || prev[id];
                      if (row) next[id] = row;
                    }
                    return next;
                  });
                },
              }}
              onRow={(row) => ({
                onDoubleClick: () => {
                  if (String(row.label || '').toLowerCase() === 'disease') {
                    setPanoramaTarget({ diseaseId: row.id });
                  } else {
                    openReviewWorkspace(row);
                  }
                },
                style: { cursor: 'pointer' },
              })}
              pagination={{
                current: page,
                pageSize,
                total: filteredTotal,
                showSizeChanger: true,
                pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50, 100],
                showTotal: (total) => `共 ${total} 条`,
                onChange: (p, ps) => {
                  setPage(ps === pageSize ? p : 1);
                  setPageSize(ps);
                },
              }}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={
                      filters.status === 'unattached'
                        ? '当前没有未挂靠的游离节点'
                        : counts.all === 0
                          ? '暂无节点数据，在「文档管理」提取图谱后会出现在这里'
                          : '当前筛选条件下暂无匹配节点'
                    }
                  />
                ),
              }}
            />
          </div>
        </div>
      )}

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
        onRelationsApplied={() => bumpAllRefresh()}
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

      {inlineReviewTarget && (
        <InlineNodeReviewDrawer
          key={inlineReviewTarget.id}
          target={inlineReviewTarget}
          refreshKey={workspaceRefreshKey}
          onClose={() => setInlineReviewTarget(undefined)}
          onChanged={handleInlineNodeChanged}
          onResolveExamBasis={openResolveExamBasis}
          onAiVerify={(node) => void openSingleNodeAiReview(node, { initialTab: 'properties', autoStart: true })}
          nodeTypeOptions={nodeTypeOptions}
          docMap={docMap}
          propLabelMap={propLabelMap}
          openSourceView={openSourceView}
        />
      )}

      <EditRelationModal
        editingRelation={editingRelation || undefined}
        editingRelationFields={editingRelationFields}
        openSourceView={openSourceView}
        setEditingRelId={(id) => {
          if (!id) setEditingRelation(null);
        }}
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
