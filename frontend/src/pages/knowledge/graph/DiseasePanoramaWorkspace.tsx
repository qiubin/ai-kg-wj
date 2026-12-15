import {
  ArrowLeftOutlined,
  CheckOutlined,
  CloudUploadOutlined,
  DatabaseOutlined,
  DeploymentUnitOutlined,
  EllipsisOutlined,
  FilterOutlined,
  LinkOutlined,
  NodeIndexOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons';
import { Alert, Button, Dropdown, Input, Popconfirm, Spin, message } from 'antd';
import type { MenuProps } from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  approveBasisStandard,
  approveGeneratedRule,
  deleteKgRelationship,
  getDiseaseSubgraph,
  getNodeNeighborsGraph,
  kgReviewBatch,
  rejectBasisStandard,
  rejectGeneratedRule,
  type DiseaseSubgraphResponse,
  type KgNodeRelationshipItem,
  type SubgraphEdge,
  type SubgraphNode,
  type SubgraphRule,
  type SubgraphStandard,
} from '../../../api/knowledge';
import { errorText, type GraphRelationDefinition, type MergeNodeRow } from './constants';
import { GraphCanvasView } from './GraphCanvasView';
import { GraphInspectorPanel } from './GraphInspectorPanel';
import { PanoramaAllNodesView } from './PanoramaAllNodesView';
import {
  buildSubgraphIndex,
  type InspectorSelection,
} from './panoramaTypes';
import { NewRelationModal } from './RelationsTab';
import type { NodeTableRow } from './nodeTableColumns';

export type EditablePanoramaRelation = KgNodeRelationshipItem & {
  start_node_label?: string;
  end_node_label?: string;
};

interface DiseasePanoramaWorkspaceProps {
  diseaseId: string;
  initialExtraIds?: string[];
  refreshKey: number;
  labelToNameMap: Record<string, string>;
  propLabelMap: Record<string, string>;
  relationOptionsFor: (source: string, target: string) => GraphRelationDefinition[];
  syncing: boolean;
  onExit: () => void;
  onChanged: () => void;
  onSyncNodes: (nodeIds: string[]) => Promise<void>;
  onEditNodeDrawer: (node: SubgraphNode) => void;
  onOpenClassicWorkspace: (node: NodeTableRow) => void;
  onResolveExamBasis: (node: NodeTableRow) => void;
  onEditRelation: (rel: EditablePanoramaRelation) => void;
  onAiReviewNodes: (nodes: SubgraphNode[]) => void;
  onAiReviewRelation: (centerNode: NodeTableRow, rel: KgNodeRelationshipItem) => void;
  onMergeNodes: (candidates: MergeNodeRow[]) => void;
  onOpenSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}

function toRelationshipItem(
  edge: SubgraphEdge,
  index: ReturnType<typeof buildSubgraphIndex>,
): EditablePanoramaRelation {
  const src = index.nodeById.get(edge.source);
  const dst = index.nodeById.get(edge.target);
  return {
    id: edge.id,
    doc_id: edge.doc_id || undefined,
    doc_title: edge.doc_title,
    start_node_id: edge.start_node_id,
    start_node_name: edge.start_node_name,
    start_node_label: src?.label,
    end_node_id: edge.end_node_id,
    end_node_name: edge.end_node_name,
    end_node_label: dst?.label,
    relation_type: edge.relation_type,
    relation_name: edge.relation_name,
    relation_display_name: edge.relation_display_name,
    direction: 'outbound',
    properties: edge.properties || {},
    status: edge.status,
    quality_flags: edge.quality_flags || [],
    has_issue: edge.has_issue,
    issue_flags: edge.issue_flags || [],
    evidence_json: edge.evidence_json || undefined,
    is_synced: edge.is_synced,
    other_node: dst
      ? {
          id: dst.id,
          name: dst.name,
          label: dst.label,
          code: dst.code,
          code_from_dict: dst.code_from_dict,
          status: dst.status,
          is_synced: dst.is_synced,
        }
      : undefined,
  };
}

export function DiseasePanoramaWorkspace({
  diseaseId,
  initialExtraIds = [],
  refreshKey,
  labelToNameMap,
  propLabelMap,
  relationOptionsFor,
  syncing,
  onExit,
  onChanged,
  onSyncNodes,
  onEditNodeDrawer,
  onOpenClassicWorkspace,
  onResolveExamBasis,
  onEditRelation,
  onAiReviewNodes,
  onAiReviewRelation,
  onMergeNodes,
  onOpenSourceView,
}: DiseasePanoramaWorkspaceProps) {
  const [extraDiseaseIds, setExtraDiseaseIds] = useState<string[]>(initialExtraIds);
  const [subgraph, setSubgraph] = useState<DiseaseSubgraphResponse | null>(null);
  const [extraNodes, setExtraNodes] = useState<SubgraphNode[]>([]);
  const [extraEdges, setExtraEdges] = useState<SubgraphEdge[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [manualReloadKey, setManualReloadKey] = useState(0);

  const [viewMode, setViewMode] = useState<'graph' | 'all_nodes'>('graph');
  const [onlyPending, setOnlyPending] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');

  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [selection, setSelection] = useState<InspectorSelection>({ kind: 'none' });
  const [newRelationNode, setNewRelationNode] = useState<SubgraphNode | null>(null);
  const [focusSignal, setFocusSignal] = useState<{
    token: number;
    kind: 'node' | 'edge' | 'standard' | 'rule';
    id: string;
    anchorNodeId?: string;
  } | null>(null);
  const [expandCommand, setExpandCommand] = useState<{
    token: number;
    nodeId: string;
    action: 'expand' | 'collapse' | 'expand_external';
  } | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(searchInput.trim()), 220);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    setExtraDiseaseIds(initialExtraIds);
    setSelection({ kind: 'none' });
    setInspectorOpen(false);
    setExtraNodes([]);
    setExtraEdges([]);
  }, [diseaseId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && inspectorOpen && !newRelationNode) {
        setInspectorOpen(false);
        setSelection({ kind: 'none' });
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [inspectorOpen, newRelationNode]);

  const extraIdsParam = extraDiseaseIds.join(',');

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError('');
    getDiseaseSubgraph(
      diseaseId,
      { extra_disease_ids: extraIdsParam || undefined, max_depth: 4 },
      ctrl.signal,
    )
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setSubgraph(res);
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setError(errorText(err));
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [diseaseId, extraIdsParam, refreshKey, manualReloadKey]);

  const index = useMemo(
    () => buildSubgraphIndex(subgraph, extraNodes, extraEdges),
    [subgraph, extraNodes, extraEdges],
  );

  // 统一经由 onChanged 递增父级 refreshKey，避免双重刷新
  const triggerReload = useCallback(() => {
    onChanged();
  }, [onChanged]);

  const primaryRoot = subgraph?.root_nodes?.[0];

  const handleExpandExternalNode = useCallback(
    async (nodeId: string) => {
      try {
        const excludeIds = [...index.nodeById.keys()].join(',');
        const res = await getNodeNeighborsGraph(nodeId, { exclude_ids: excludeIds, limit: 60 });
        if (!res.nodes.length && !res.edges.length) {
          message.info('没有更多未展示的跨病种关联节点');
          return;
        }
        setExtraNodes((prev) => {
          const seen = new Set(prev.map((x) => x.id));
          return [...prev, ...res.nodes.filter((x) => !seen.has(x.id))];
        });
        setExtraEdges((prev) => {
          const seen = new Set(prev.map((x) => x.id));
          return [...prev, ...res.edges.filter((x) => !seen.has(x.id))];
        });
        message.success(`已展开 ${res.nodes.length} 个跨病种关联节点`);
      } catch (err) {
        message.error(`展开跨病种关联失败：${errorText(err)}`);
      }
    },
    [index.nodeById],
  );

  const handleReviewNode = useCallback(
    async (nodeId: string, action: 'approve' | 'reject') => {
      try {
        await kgReviewBatch({ action, node_ids: [nodeId] });
        message.success(action === 'approve' ? '节点已确认通过' : '节点已驳回（可在已驳回视图撤销）');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleBatchReviewNodes = useCallback(
    (nodeIds: string[], action: 'approve' | 'reject') => {
      if (!nodeIds.length) return;
      void (async () => {
        try {
          const res = await kgReviewBatch({ action, node_ids: nodeIds });
          message.success(
            action === 'approve'
              ? `已批量确认 ${res.nodes} 个节点`
              : `已批量驳回 ${res.nodes} 个节点（可撤销）`,
          );
          triggerReload();
        } catch (err) {
          message.error(`批量操作失败：${errorText(err)}`);
        }
      })();
    },
    [triggerReload],
  );

  const handleReviewEdge = useCallback(
    async (edgeId: string, action: 'approve' | 'reject') => {
      try {
        await kgReviewBatch({ action, rel_ids: [edgeId] });
        message.success(action === 'approve' ? '关系已确认通过' : '关系已驳回');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleDeleteEdge = useCallback(
    async (edge: SubgraphEdge) => {
      try {
        await deleteKgRelationship(edge.id);
        message.success('关系已删除');
        triggerReload();
      } catch (err) {
        message.error(`删除失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleApproveStandard = useCallback(
    async (std: SubgraphStandard) => {
      try {
        await approveBasisStandard(std.id);
        message.success('单项标准已审核通过');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleRejectStandard = useCallback(
    async (std: SubgraphStandard) => {
      try {
        await rejectBasisStandard(std.id, '人工不采用');
        message.success('已不采用该单项标准');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleApproveRule = useCallback(
    async (rule: SubgraphRule) => {
      try {
        await approveGeneratedRule(rule.id);
        message.success('组合规则已审核通过');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleRejectRule = useCallback(
    async (rule: SubgraphRule) => {
      try {
        await rejectGeneratedRule(rule.id, '人工不采用');
        message.success('已不采用该组合规则');
        triggerReload();
      } catch (err) {
        message.error(`操作失败：${errorText(err)}`);
      }
    },
    [triggerReload],
  );

  const handleFocusItem = useCallback(
    (item: { kind: 'node' | 'edge' | 'standard' | 'rule'; id: string; anchorNodeId?: string }) => {
      setViewMode('graph');
      setFocusSignal({ token: Date.now(), ...item });
    },
    [],
  );

  const handleSelectFromCanvas = useCallback((sel: InspectorSelection) => {
    setSelection(sel);
    setInspectorOpen(sel.kind !== 'none');
  }, []);

  const handleOpenPendingQueue = useCallback(() => {
    setSelection({ kind: 'none' });
    setInspectorOpen(true);
  }, []);

  const toggleSiblingDisease = useCallback((sid: string) => {
    setExtraDiseaseIds((prev) =>
      prev.includes(sid) ? prev.filter((id) => id !== sid) : [...prev, sid],
    );
  }, []);

  const moreMenuItems: MenuProps['items'] = useMemo(() => {
    const items: MenuProps['items'] = [
      {
        key: 'pending_queue',
        icon: <UnorderedListOutlined />,
        label: `待审快捷队列${subgraph ? ` (${subgraph.summary.total_pending})` : ''}`,
        onClick: handleOpenPendingQueue,
      },
      {
        key: 'only_pending',
        icon: onlyPending ? <CheckOutlined style={{ color: '#0071e3' }} /> : <FilterOutlined />,
        label: onlyPending ? '退出「仅看待审」筛选' : '仅看待审节点与关系',
        onClick: () => setOnlyPending((v) => !v),
      },
    ];

    if (primaryRoot) {
      items.push({
        key: 'new_relation',
        icon: <PlusOutlined />,
        label: '新建关联关系',
        onClick: () => setNewRelationNode(primaryRoot),
      });
    }

    if (subgraph && subgraph.sibling_diseases.length > 0) {
      items.push({
        key: 'siblings',
        icon: <LinkOutlined />,
        label: `联合同文档病种${extraDiseaseIds.length > 0 ? ` (${extraDiseaseIds.length})` : ''}`,
        children: subgraph.sibling_diseases.map((s) => {
          const checked = extraDiseaseIds.includes(s.id);
          return {
            key: `sib:${s.id}`,
            icon: checked ? <CheckOutlined style={{ color: '#0071e3' }} /> : undefined,
            label: `${s.name} (${s.neighbor_count})`,
            onClick: () => toggleSiblingDisease(s.id),
          };
        }),
      });
    }

    items.push({ type: 'divider' });

    if (primaryRoot) {
      items.push({
        key: 'classic',
        icon: <NodeIndexOutlined />,
        label: '经典 6 页签详细审核台',
        onClick: () => onOpenClassicWorkspace(primaryRoot as unknown as NodeTableRow),
      });
    }

    items.push({
      key: 'refresh',
      icon: <ReloadOutlined />,
      label: '刷新图谱数据',
      onClick: () => setManualReloadKey((k) => k + 1),
    });

    return items;
  }, [
    subgraph,
    onlyPending,
    extraDiseaseIds,
    primaryRoot,
    handleOpenPendingQueue,
    toggleSiblingDisease,
    onOpenClassicWorkspace,
  ]);

  const drawerNode = subgraph ? (
    <div className={`pano-drawer-shell ${inspectorOpen ? 'is-open' : ''}`}>
      <GraphInspectorPanel
        subgraph={subgraph}
        index={index}
        selection={selection}
        propLabelMap={propLabelMap}
        onClosePanel={() => {
          setInspectorOpen(false);
          setSelection({ kind: 'none' });
        }}
        onSelect={setSelection}
        onFocusItem={handleFocusItem}
        onExpandNode={(nodeId, action) => setExpandCommand({ token: Date.now(), nodeId, action })}
        onReviewNode={handleReviewNode}
        onEditNodeDrawer={onEditNodeDrawer}
        onCreateRelationForNode={(node) => setNewRelationNode(node)}
        onOpenClassicWorkspace={(node) => onOpenClassicWorkspace(node as unknown as NodeTableRow)}
        onResolveExamBasis={(node) => onResolveExamBasis(node as unknown as NodeTableRow)}
        onAiReviewNode={(node) => onAiReviewNodes([node])}
        onReviewEdge={handleReviewEdge}
        onEditEdge={(edge) => onEditRelation(toRelationshipItem(edge, index))}
        onDeleteEdge={handleDeleteEdge}
        onAiReviewEdge={(edge) => {
          const center = (index.nodeById.get(edge.source) || primaryRoot) as unknown as NodeTableRow | undefined;
          if (center) onAiReviewRelation(center, toRelationshipItem(edge, index));
        }}
        onApproveStandard={handleApproveStandard}
        onRejectStandard={handleRejectStandard}
        onApproveRule={handleApproveRule}
        onRejectRule={handleRejectRule}
        onOpenSourceView={onOpenSourceView}
      />
    </div>
  ) : null;

  return (
    <div className="pano-page">
      {/* Apple / Google 极简顶部导航栏 */}
      <div className="pano-header">
        <div className="pano-header-left">
          <button type="button" className="pano-back-btn" onClick={onExit}>
            <ArrowLeftOutlined />
            <span>返回</span>
          </button>

          <div className="pano-title-group">
            <h2 className="pano-title" title={primaryRoot?.name}>
              {primaryRoot?.name || '加载中…'}
            </h2>
            {primaryRoot?.code && <span className="pano-code-pill">{primaryRoot.code}</span>}
            {subgraph && subgraph.summary.total_pending > 0 && (
              <button
                type="button"
                className="pano-pending-pill"
                onClick={handleOpenPendingQueue}
                title="打开待审快捷队列"
              >
                <span className="pano-pending-dot" />
                <span>{subgraph.summary.total_pending} 待审</span>
              </button>
            )}
            {onlyPending && (
              <button
                type="button"
                className="pano-filter-chip"
                onClick={() => setOnlyPending(false)}
              >
                仅看待审 ×
              </button>
            )}
            {extraDiseaseIds.length > 0 && (
              <button
                type="button"
                className="pano-filter-chip"
                onClick={() => setExtraDiseaseIds([])}
              >
                +{extraDiseaseIds.length} 联合病种 ×
              </button>
            )}
          </div>
        </div>

        <div className="pano-header-right">
          {viewMode === 'graph' && <Input
            size="small"
            allowClear
            className="pano-search-pill"
            prefix={<SearchOutlined style={{ color: '#86868b', fontSize: 13 }} />}
            placeholder="搜索节点或编码"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
          />}

          <div className="pano-view-switch" role="tablist" aria-label="视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'graph'}
              className={`pano-view-tab ${viewMode === 'graph' ? 'is-active' : ''}`}
              onClick={() => setViewMode('graph')}
            >
              <DeploymentUnitOutlined />
              <span>图谱</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'all_nodes'}
              className={`pano-view-tab ${viewMode === 'all_nodes' ? 'is-active' : ''}`}
              onClick={() => setViewMode('all_nodes')}
            >
              <DatabaseOutlined />
              <span>全部节点{subgraph ? ` (${subgraph.summary.total_nodes})` : ''}</span>
            </button>
          </div>

          {subgraph && (
            <Popconfirm
              title={`同步「${primaryRoot?.name || '当前病种'}」到 CDSS？`}
              description="将同步该病种节点、多跳关联关系以及对应依据标准与组合规则"
              okText="确认同步"
              cancelText="取消"
              onConfirm={() => void onSyncNodes(subgraph.root_ids)}
            >
              <Button
                type="primary"
                size="small"
                className="pano-primary-pill"
                icon={<CloudUploadOutlined />}
                loading={syncing}
              >
                同步
              </Button>
            </Popconfirm>
          )}

          <Dropdown menu={{ items: moreMenuItems }} trigger={['click']} placement="bottomRight">
            <button type="button" className="pano-icon-pill" aria-label="更多操作">
              <EllipsisOutlined />
            </button>
          </Dropdown>
        </div>
      </div>

      {/* 主区域 */}
      <div className="pano-body">
        {loading && !subgraph ? (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <Spin size="large" tip="正在加载病种全景图谱…" />
          </div>
        ) : error && !subgraph ? (
          <div style={{ flex: 1, padding: 24 }}>
            <Alert
              type="error"
              showIcon
              message="加载病种全景失败"
              description={error}
              action={<Button onClick={() => setManualReloadKey((k) => k + 1)}>重试</Button>}
            />
          </div>
        ) : subgraph ? (
          viewMode === 'graph' ? (
            <GraphCanvasView
              index={index}
              onlyPending={onlyPending}
              inspectorOpen={inspectorOpen}
              searchKeyword={debouncedSearch}
              selection={selection}
              onSelect={handleSelectFromCanvas}
              focusSignal={focusSignal}
              expandCommand={expandCommand}
              onExpandExternalNode={handleExpandExternalNode}
              drawerSlot={drawerNode}
            />
          ) : (
            <>
              <PanoramaAllNodesView
                index={index}
                onlyPending={onlyPending}
                initialKeyword={searchInput}
                onResetScope={() => setOnlyPending(false)}
                onSelect={handleSelectFromCanvas}
                onLocateInGraph={handleFocusItem}
                onEditNodeDrawer={onEditNodeDrawer}
                onResolveExamBasis={(node) => onResolveExamBasis(node as unknown as NodeTableRow)}
                onBatchReviewNodes={handleBatchReviewNodes}
                onBatchAiReviewNodes={(ids) => {
                  const targets = ids
                    .map((id) => index.nodeById.get(id))
                    .filter((x): x is SubgraphNode => Boolean(x));
                  if (targets.length) onAiReviewNodes(targets);
                }}
                onBatchMergeNodes={(ids) => {
                  const targets = ids
                    .map((id) => index.nodeById.get(id))
                    .filter((x): x is SubgraphNode => Boolean(x));
                  if (targets.length) onMergeNodes(targets as unknown as MergeNodeRow[]);
                }}
                onOpenSourceView={onOpenSourceView}
              />
              {drawerNode}
            </>
          )
        ) : null}
      </div>

      {/* 全景工作台内直接新建关联关系 */}
      {newRelationNode && (
        <NewRelationModal
          open={Boolean(newRelationNode)}
          onClose={() => setNewRelationNode(null)}
          selectedNode={newRelationNode as unknown as MergeNodeRow & Record<string, any>}
          labelToNameMap={labelToNameMap}
          relationOptionsFor={relationOptionsFor}
          onCreated={triggerReload}
        />
      )}
    </div>
  );
}

export default DiseasePanoramaWorkspace;
