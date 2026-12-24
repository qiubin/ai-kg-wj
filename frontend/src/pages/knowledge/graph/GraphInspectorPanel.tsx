import { CloseOutlined } from '@ant-design/icons';
import { Button, Empty, Segmented, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type {
  DiseaseSubgraphResponse,
  SubgraphEdge,
  SubgraphNode,
  SubgraphRule,
  SubgraphStandard,
} from '../../../api/knowledge';
import {
  EdgeInspectorView,
  NodeInspectorView,
  RuleInspectorView,
  StandardInspectorView,
  type SharedInspectorActionProps,
} from './InspectorItemViews';
import type { InspectorSelection, SubgraphIndex } from './panoramaTypes';

interface GraphInspectorPanelProps {
  subgraph: DiseaseSubgraphResponse;
  index: SubgraphIndex;
  selection: InspectorSelection;
  propLabelMap: Record<string, string>;
  onClosePanel: () => void;
  onSelect: (sel: InspectorSelection) => void;
  onFocusItem: (item: { kind: 'node' | 'edge' | 'standard' | 'rule'; id: string; anchorNodeId?: string }) => void;
  onExpandNode: (nodeId: string, action: 'expand' | 'collapse' | 'expand_external') => void;
  onReviewNode: (nodeId: string, action: 'approve' | 'reject') => Promise<void>;
  onEditNodeDrawer: (node: SubgraphNode) => void;
  onCreateRelationForNode: (node: SubgraphNode) => void;
  onOpenClassicWorkspace: (node: SubgraphNode) => void;
  onResolveExamBasis: (node: SubgraphNode) => void;
  onAiReviewNode: (node: SubgraphNode) => void;
  onReviewEdge: (edgeId: string, action: 'approve' | 'reject') => Promise<void>;
  onEditEdge: (edge: SubgraphEdge) => void;
  onDeleteEdge: (edge: SubgraphEdge) => Promise<void>;
  onAiReviewEdge: (edge: SubgraphEdge) => void;
  onApproveStandard: (std: SubgraphStandard) => Promise<void>;
  onRejectStandard: (std: SubgraphStandard) => Promise<void>;
  onApproveRule: (rule: SubgraphRule) => Promise<void>;
  onRejectRule: (rule: SubgraphRule) => Promise<void>;
  onOpenSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}

export function GraphInspectorPanel(props: GraphInspectorPanelProps) {
  const { subgraph, index, selection, onClosePanel, onSelect, onFocusItem } = props;
  const [queueFilter, setQueueFilter] = useState<'all' | 'node' | 'edge' | 'rule_std'>('all');
  const [busyKey, setBusyKey] = useState<string>('');

  const filteredQueue = useMemo(() => {
    return index.pendingQueue.filter((item) => {
      if (queueFilter === 'all') return true;
      if (queueFilter === 'rule_std') return item.kind === 'standard' || item.kind === 'rule';
      return item.kind === queueFilter;
    });
  }, [index.pendingQueue, queueFilter]);

  const jumpNextPending = (currentKey?: string) => {
    const list = index.pendingQueue;
    if (!list.length) {
      onSelect({ kind: 'none' });
      return;
    }
    const idx = currentKey ? list.findIndex((x) => x.key === currentKey) : -1;
    const next = list[(idx + 1) % list.length];
    if (next && next.key !== currentKey) {
      onSelect({ kind: next.kind, id: next.id } as InspectorSelection);
      onFocusItem({ kind: next.kind, id: next.id, anchorNodeId: next.anchorNodeId });
    } else {
      onSelect({ kind: 'none' });
    }
  };

  const runAction = async (key: string, fn: () => Promise<void>, autoAdvanceFrom?: string) => {
    if (busyKey) return;
    setBusyKey(key);
    try {
      await fn();
      if (autoAdvanceFrom) jumpNextPending(autoAdvanceFrom);
    } finally {
      setBusyKey('');
    }
  };

  const shared: SharedInspectorActionProps = {
    index: props.index,
    propLabelMap: props.propLabelMap,
    busyKey,
    runAction,
    jumpNextPending,
    onClosePanel: props.onClosePanel,
    onSelect: props.onSelect,
    onFocusItem: props.onFocusItem,
    onExpandNode: props.onExpandNode,
    onReviewNode: props.onReviewNode,
    onEditNodeDrawer: props.onEditNodeDrawer,
    onCreateRelationForNode: props.onCreateRelationForNode,
    onOpenClassicWorkspace: props.onOpenClassicWorkspace,
    onResolveExamBasis: props.onResolveExamBasis,
    onAiReviewNode: props.onAiReviewNode,
    onReviewEdge: props.onReviewEdge,
    onEditEdge: props.onEditEdge,
    onDeleteEdge: props.onDeleteEdge,
    onAiReviewEdge: props.onAiReviewEdge,
    onApproveStandard: props.onApproveStandard,
    onRejectStandard: props.onRejectStandard,
    onApproveRule: props.onApproveRule,
    onRejectRule: props.onRejectRule,
    onOpenSourceView: props.onOpenSourceView,
  };

  if (selection.kind === 'node') {
    return <NodeInspectorView {...shared} nodeId={selection.id} />;
  }
  if (selection.kind === 'edge') {
    return <EdgeInspectorView {...shared} edgeId={selection.id} />;
  }
  if (selection.kind === 'standard') {
    return <StandardInspectorView {...shared} standardId={selection.id} />;
  }
  if (selection.kind === 'rule') {
    return <RuleInspectorView {...shared} ruleId={selection.id} />;
  }

  // 全景 KPI + 待审快捷队列
  const sum = subgraph.summary;
  const codedPct = sum.coded_rate != null ? `${Math.round(sum.coded_rate * 100)}%` : '—';

  return (
    <div className="pano-inspector">
      <div className="pano-inspector-head">
        <div>
          <Typography.Text strong style={{ fontSize: 15, color: '#1d1d1f' }}>
            病种全景审核台
          </Typography.Text>
          <div style={{ fontSize: 12, color: '#6e6e73', marginTop: 2 }}>
            点击画布节点或下方待审项即可原地审核
          </div>
        </div>
        <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
      </div>

      <div className="pano-inspector-body">
        <div className="pano-kpi-grid">
          <div className="pano-kpi-card">
            <div className="pano-kpi-label">全景节点（含多跳）</div>
            <div className="pano-kpi-value">
              {sum.total_nodes}
              {sum.hop2plus_nodes > 0 && (
                <span style={{ fontSize: 12, fontWeight: 500, color: '#0066cc', marginLeft: 6 }}>
                  +{sum.hop2plus_nodes} 多跳
                </span>
              )}
            </div>
          </div>
          <div className="pano-kpi-card">
            <div className="pano-kpi-label">全景关系</div>
            <div className="pano-kpi-value">
              {sum.total_edges}
              {sum.hop2plus_edges > 0 && (
                <span style={{ fontSize: 12, fontWeight: 500, color: '#0066cc', marginLeft: 6 }}>
                  +{sum.hop2plus_edges} 多跳
                </span>
              )}
            </div>
          </div>
          <div className="pano-kpi-card">
            <div className="pano-kpi-label">标准与规则</div>
            <div className="pano-kpi-value">
              {sum.standards_count} / {sum.rules_count}
            </div>
          </div>
          <div className="pano-kpi-card">
            <div className="pano-kpi-label">标准挂码率</div>
            <div className="pano-kpi-value" style={{ color: '#0066cc' }}>
              {codedPct}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <Typography.Text strong style={{ fontSize: 13.5 }}>
              待审快捷队列 ({index.pendingQueue.length})
            </Typography.Text>
            {index.pendingQueue.length > 0 && (
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => jumpNextPending()}>
                开始连续审 →
              </Button>
            )}
          </div>

          {index.pendingQueue.length > 0 && (
            <Segmented
              size="small"
              block
              value={queueFilter}
              onChange={(v) => setQueueFilter(v as typeof queueFilter)}
              options={[
                { value: 'all', label: `全部 ${index.pendingQueue.length}` },
                { value: 'node', label: `节点 ${index.pendingQueue.filter((x) => x.kind === 'node').length}` },
                { value: 'edge', label: `关系 ${index.pendingQueue.filter((x) => x.kind === 'edge').length}` },
                {
                  value: 'rule_std',
                  label: `规则 ${index.pendingQueue.filter((x) => x.kind === 'standard' || x.kind === 'rule').length}`,
                },
              ]}
            />
          )}

          {filteredQueue.length === 0 ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={index.pendingQueue.length === 0 ? '该病种所有待审项均已清零' : '此分类下暂无待审项'}
            />
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
              {filteredQueue.map((item) => (
                <div
                  key={item.key}
                  className="pano-queue-item"
                  onClick={() => {
                    onSelect({ kind: item.kind, id: item.id } as InspectorSelection);
                    onFocusItem({ kind: item.kind, id: item.id, anchorNodeId: item.anchorNodeId });
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                    <Typography.Text strong style={{ fontSize: 13, color: '#1d1d1f' }}>
                      {item.title}
                    </Typography.Text>
                    <Tag
                      bordered={false}
                      color={item.severity === 'error' ? 'error' : 'gold'}
                      style={{ margin: 0, borderRadius: 99, fontSize: 11, flexShrink: 0 }}
                    >
                      {item.badge}
                    </Tag>
                  </div>
                  <div style={{ fontSize: 11.5, color: '#6e6e73', marginTop: 3 }}>{item.subtitle}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
