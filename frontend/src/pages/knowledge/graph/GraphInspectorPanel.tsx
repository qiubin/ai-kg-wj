import {
  BookOutlined,
  CheckOutlined,
  CloseOutlined,
  DeleteOutlined,
  EditOutlined,
  ExpandAltOutlined,
  FileTextOutlined,
  LinkOutlined,
  NodeIndexOutlined,
  RightOutlined,
  RobotOutlined,
  ShrinkOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Button, Empty, Popconfirm, Segmented, Space, Tag, Tooltip, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type {
  DiseaseSubgraphResponse,
  SubgraphEdge,
  SubgraphNode,
  SubgraphRule,
  SubgraphStandard,
} from '../../../api/knowledge';
import { extractIssueTags } from './constants';
import {
  countExpandableChildren,
  extractEdgeEvidence,
  extractNodeEvidence,
  formatJudgmentSummary,
  getNodeVisual,
  type InspectorSelection,
  type SubgraphIndex,
} from './panoramaTypes';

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

const REL_PROP_LABELS: Record<string, string> = {
  direction: '方向',
  polarity: '极性',
  role: '依据角色',
  strength: '权重',
  reference_range: '参考范围',
  source_name: '出处章节',
};

export function GraphInspectorPanel({
  subgraph,
  index,
  selection,
  propLabelMap,
  onClosePanel,
  onSelect,
  onFocusItem,
  onExpandNode,
  onReviewNode,
  onEditNodeDrawer,
  onOpenClassicWorkspace,
  onResolveExamBasis,
  onAiReviewNode,
  onReviewEdge,
  onEditEdge,
  onDeleteEdge,
  onAiReviewEdge,
  onApproveStandard,
  onRejectStandard,
  onApproveRule,
  onRejectRule,
  onOpenSourceView,
}: GraphInspectorPanelProps) {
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
      if (autoAdvanceFrom) {
        jumpNextPending(autoAdvanceFrom);
      }
    } finally {
      setBusyKey('');
    }
  };

  // ── 1. 选中具体节点 ───────────────────────────────────────────────────────
  if (selection.kind === 'node') {
    const node = index.nodeById.get(selection.id);
    if (!node) {
      return (
        <div className="pano-inspector">
          <div className="pano-inspector-head">
            <Typography.Text strong>节点信息</Typography.Text>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </div>
          <div className="pano-inspector-body">
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该节点已被移除或不再在当前视图中" />
          </div>
        </div>
      );
    }

    const vis = getNodeVisual(node.label);
    const isRoot = index.rootSet.has(node.id);
    const childCount = countExpandableChildren(index, node.id);
    const evidence = extractNodeEvidence(node);
    const issueTags = extractIssueTags(node.hard_issue_flags);
    const propEntries = Object.entries(node.properties || {}).filter(([, v]) => String(v ?? '').trim() !== '');
    const outEdges = (index.outEdgesByNode.get(node.id) || []).filter((e) => !index.rootSet.has(e.target));
    const linkedStds = index.standardsByNodeId.get(node.id) || [];
    const linkedRules = index.rulesByNodeId.get(node.id) || [];
    const canResolveBasis = node.label === 'ExamBasis' && !node.dict_term_code;

    return (
      <div className="pano-inspector">
        <div className="pano-inspector-head">
          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span
                style={{
                  display: 'inline-block',
                  width: 10,
                  height: 10,
                  borderRadius: '50%',
                  background: vis.color,
                  flexShrink: 0,
                }}
              />
              <Typography.Text strong style={{ fontSize: 16, color: '#1d1d1f', letterSpacing: '-0.02em' }}>
                {node.name}
              </Typography.Text>
            </div>
            <Space size={6} wrap style={{ marginTop: 6 }}>
              <Tag bordered={false} style={{ margin: 0, background: '#f1f5f9', color: '#334155', fontSize: 11.5 }}>
                {vis.shortName}
              </Tag>
              {node.code ? (
                <span className="pano-code-pill">{node.code}</span>
              ) : (
                <span style={{ fontSize: 11.5, color: '#94a3b8' }}>无标准码</span>
              )}
              <Tag bordered={false} color={node.status === 'pending' ? 'gold' : 'green'} style={{ margin: 0 }}>
                {node.status === 'pending' ? '待确认' : '已确认'}
              </Tag>
              {node.depth >= 2 && (
                <Tag bordered={false} color="blue" style={{ margin: 0, fontSize: 11 }}>
                  {node.depth} 跳节点
                </Tag>
              )}
            </Space>
          </div>
          <Space size={2}>
            <Tooltip title="返回全景总览">
              <Button type="text" size="small" onClick={() => onSelect({ kind: 'none' })}>
                总览
              </Button>
            </Tooltip>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </Space>
        </div>

        <div className="pano-inspector-body">
          {/* 快捷审核动作条 */}
          <Space size={6} wrap>
            {node.status === 'pending' && (
              <Button
                type="primary"
                size="small"
                icon={<CheckOutlined />}
                loading={busyKey === `approve:${node.id}`}
                onClick={() =>
                  void runAction(
                    `approve:${node.id}`,
                    () => onReviewNode(node.id, 'approve'),
                    `node:${node.id}`,
                  )
                }
              >
                确认通过
              </Button>
            )}
            {!isRoot && (
              <Popconfirm
                title={`驳回节点「${node.name}」？`}
                description="驳回后将移出图谱，可在「全库节点 → 已驳回」撤销恢复"
                okText="确认驳回"
                okButtonProps={{ danger: true }}
                cancelText="取消"
                onConfirm={() =>
                  void runAction(
                    `reject:${node.id}`,
                    () => onReviewNode(node.id, 'reject'),
                    `node:${node.id}`,
                  )
                }
              >
                <Button size="small" danger icon={<StopOutlined />} loading={busyKey === `reject:${node.id}`}>
                  驳回
                </Button>
              </Popconfirm>
            )}
            {canResolveBasis && (
              <Button size="small" icon={<BookOutlined />} onClick={() => onResolveExamBasis(node)}>
                补字典
              </Button>
            )}
            <Button size="small" icon={<EditOutlined />} onClick={() => onEditNodeDrawer(node)}>
              编辑属性
            </Button>
            <Button size="small" icon={<RobotOutlined />} onClick={() => onAiReviewNode(node)}>
              AI 核对
            </Button>
          </Space>

          {/* 画布逐层展开控制 */}
          {(!isRoot && (childCount > 0 || node.external_neighbor_count > 0)) && (
            <div className="pano-section-card" style={{ padding: '10px 12px' }}>
              <Space size={6} wrap>
                {childCount > 0 && (
                  <>
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      icon={<ExpandAltOutlined />}
                      onClick={() => onExpandNode(node.id, 'expand')}
                    >
                      展开全部下级 ({childCount})
                    </Button>
                    <Button
                      size="small"
                      icon={<ShrinkOutlined />}
                      onClick={() => onExpandNode(node.id, 'collapse')}
                    >
                      收起下级
                    </Button>
                  </>
                )}
                {node.external_neighbor_count > 0 && (
                  <Tooltip title="拉取该节点在当前病种之外关联的其他病种或节点">
                    <Button
                      size="small"
                      icon={<LinkOutlined />}
                      onClick={() => onExpandNode(node.id, 'expand_external')}
                    >
                      展开跨病种关联 (+{node.external_neighbor_count})
                    </Button>
                  </Tooltip>
                )}
              </Space>
            </div>
          )}

          {/* 问题标记 */}
          {(issueTags.length > 0 || node.conflict_count > 0) && (
            <div className="pano-section-card" style={{ borderColor: '#fde68a', background: '#fffbeb' }}>
              <div className="pano-section-title" style={{ color: '#b45309' }}>
                待处理提示
              </div>
              <Space size={[6, 6]} wrap>
                {node.conflict_count > 0 && (
                  <Tag color="gold" bordered={false} style={{ margin: 0 }}>
                    多文档属性差异 {node.conflict_count} 项（点“编辑属性”对比采纳）
                  </Tag>
                )}
                {issueTags.map((t) => (
                  <Tooltip key={t.key} title={t.desc}>
                    <Tag color={t.severity === 'error' ? 'error' : 'warning'} bordered={false} style={{ margin: 0 }}>
                      {t.label}
                    </Tag>
                  </Tooltip>
                ))}
              </Space>
            </div>
          )}

          {/* 原文引句卡片（默认直接外露） */}
          <div className="pano-section-card">
            <div className="pano-section-title">
              <span>原文依据</span>
              {evidence?.docId && (
                <Button
                  type="link"
                  size="small"
                  style={{ padding: 0, height: 'auto', fontSize: 12 }}
                  icon={<FileTextOutlined />}
                  onClick={() =>
                    onOpenSourceView(
                      evidence.docId!,
                      evidence.chunkIndex,
                      evidence.quote,
                      evidence.page,
                      evidence.section,
                    )
                  }
                >
                  查看全文
                </Button>
              )}
            </div>
            {evidence ? (
              <div className="pano-quote-box">
                <div>{evidence.quote}</div>
                <div style={{ marginTop: 6, fontSize: 11.5, color: '#64748b' }}>
                  {node.doc_title || ''}
                  {evidence.page ? ` · 第 ${evidence.page} 页` : ''}
                  {evidence.section ? ` · ${evidence.section}` : ''}
                </div>
              </div>
            ) : (
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                暂无实体级原文引句（可点击连线查看关系依据）
              </Typography.Text>
            )}
          </div>

          {/* 下级节点预览（点击可直接在画布跳选） */}
          {outEdges.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">
                <span>下级关联 ({outEdges.length})</span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {outEdges.slice(0, 10).map((edge) => {
                  const target = index.nodeById.get(edge.target);
                  if (!target) return null;
                  const tv = getNodeVisual(target.label);
                  return (
                    <div
                      key={edge.id}
                      className="pano-queue-item"
                      style={{ padding: '7px 10px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}
                      onClick={() => {
                        onSelect({ kind: 'node', id: target.id });
                        onFocusItem({ kind: 'node', id: target.id, anchorNodeId: target.id });
                      }}
                    >
                      <div style={{ minWidth: 0, display: 'flex', alignItems: 'center', gap: 7 }}>
                        <span className="pano-legend-dot" style={{ background: tv.color }} />
                        <Typography.Text ellipsis style={{ fontSize: 12.5, color: '#0f172a' }}>
                          {target.name}
                        </Typography.Text>
                      </div>
                      <Space size={4} style={{ flexShrink: 0 }}>
                        <span style={{ fontSize: 11, color: '#64748b' }}>{edge.relation_display_name}</span>
                        <RightOutlined style={{ fontSize: 10, color: '#94a3b8' }} />
                      </Space>
                    </div>
                  );
                })}
                {outEdges.length > 10 && (
                  <Typography.Text type="secondary" style={{ fontSize: 11.5, textAlign: 'center' }}>
                    还有 {outEdges.length - 10} 个下级节点，可双击画布节点展开或切到「全部节点」查看
                  </Typography.Text>
                )}
              </div>
            </div>
          )}

          {/* 挂靠的单项标准与组合规则 */}
          {(linkedStds.length > 0 || linkedRules.length > 0) && (
            <div className="pano-section-card">
              <div className="pano-section-title">
                <span>关联标准与规则 ({linkedStds.length + linkedRules.length})</span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {linkedStds.map((st) => (
                  <div
                    key={st.id}
                    className="pano-queue-item"
                    style={{ padding: '8px 10px' }}
                    onClick={() => onSelect({ kind: 'standard', id: st.id })}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                      <Typography.Text strong style={{ fontSize: 12.5 }}>
                        标准：{formatJudgmentSummary(st.judgment)}
                      </Typography.Text>
                      <Tag bordered={false} color={st.status === 'active' ? 'green' : 'gold'} style={{ margin: 0, fontSize: 11 }}>
                        {st.status === 'active' ? '已通过' : '待审核'}
                      </Tag>
                    </div>
                  </div>
                ))}
                {linkedRules.map((rl) => (
                  <div
                    key={rl.id}
                    className="pano-queue-item"
                    style={{ padding: '8px 10px' }}
                    onClick={() => onSelect({ kind: 'rule', id: rl.id })}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                      <Typography.Text strong style={{ fontSize: 12.5 }} ellipsis>
                        规则：{rl.llm_reason || rl.rule_type}
                      </Typography.Text>
                      <Tag bordered={false} color={rl.status === 'active' ? 'green' : 'gold'} style={{ margin: 0, fontSize: 11 }}>
                        {rl.status === 'active' ? '已通过' : '待审核'}
                      </Tag>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 节点属性预览 */}
          {propEntries.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">
                <span>节点属性 ({propEntries.length})</span>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {propEntries.slice(0, 12).map(([k, v]) => (
                  <div key={k} style={{ fontSize: 12.5, lineHeight: 1.55 }}>
                    <div style={{ color: '#64748b', fontSize: 11.5 }}>{propLabelMap[k] || k}</div>
                    <div style={{ color: '#0f172a', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                      {typeof v === 'object' ? JSON.stringify(v) : String(v)}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 4 }}>
            <Button
              type="link"
              size="small"
              style={{ padding: 0 }}
              icon={<NodeIndexOutlined />}
              onClick={() => onOpenClassicWorkspace(node)}
            >
              在经典多页签工作台打开此节点
            </Button>
            {index.pendingQueue.length > 0 && (
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => jumpNextPending(`node:${node.id}`)}>
                下一条待审 →
              </Button>
            )}
          </div>
        </div>
      </div>
    );
  }

  // ── 2. 选中关系连线 ───────────────────────────────────────────────────────
  if (selection.kind === 'edge') {
    const edge = index.edgeById.get(selection.id);
    if (!edge) {
      return (
        <div className="pano-inspector">
          <div className="pano-inspector-head">
            <Typography.Text strong>关系信息</Typography.Text>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </div>
          <div className="pano-inspector-body">
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该关系已被移除" />
          </div>
        </div>
      );
    }

    const srcNode = index.nodeById.get(edge.source);
    const dstNode = index.nodeById.get(edge.target);
    const evidence = extractEdgeEvidence(edge);
    const issueTags = extractIssueTags(edge.issue_flags);
    const edgeProps = Object.entries(edge.properties || {}).filter(
      ([k, v]) => k !== 'evidence_text' && v != null && String(v).trim() !== '',
    );
    const edgeStds = index.standardsByEdgeId.get(edge.id) || [];
    const edgeRules = index.rulesByEdgeId.get(edge.id) || [];

    return (
      <div className="pano-inspector">
        <div className="pano-inspector-head">
          <div>
            <Typography.Text strong style={{ fontSize: 15, color: '#0f172a' }}>
              关系核对 · {edge.relation_display_name}
            </Typography.Text>
            <div style={{ marginTop: 6 }}>
              <Space size={6} wrap>
                <Tag bordered={false} color={edge.status === 'pending' ? 'gold' : 'green'} style={{ margin: 0 }}>
                  {edge.status === 'pending' ? '待确认' : '已确认'}
                </Tag>
                <span className="tpl-code">{edge.relation_type}</span>
              </Space>
            </div>
          </div>
          <Space size={2}>
            <Button type="text" size="small" onClick={() => onSelect({ kind: 'none' })}>
              总览
            </Button>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </Space>
        </div>

        <div className="pano-inspector-body">
          {/* 关系三元组路径（两端均可点击跳选） */}
          <div className="pano-rel-path">
            <Typography.Link
              strong
              onClick={() => {
                if (srcNode) {
                  onSelect({ kind: 'node', id: srcNode.id });
                  onFocusItem({ kind: 'node', id: srcNode.id, anchorNodeId: srcNode.id });
                }
              }}
            >
              {srcNode?.name || edge.start_node_name}
            </Typography.Link>
            <span style={{ color: '#0066cc', fontWeight: 600 }}>— {edge.relation_display_name} →</span>
            <Typography.Link
              strong
              onClick={() => {
                if (dstNode) {
                  onSelect({ kind: 'node', id: dstNode.id });
                  onFocusItem({ kind: 'node', id: dstNode.id, anchorNodeId: dstNode.id });
                }
              }}
            >
              {dstNode?.name || edge.end_node_name}
            </Typography.Link>
          </div>

          {/* 快捷操作 */}
          <Space size={6} wrap>
            {edge.status === 'pending' && (
              <Button
                type="primary"
                size="small"
                icon={<CheckOutlined />}
                loading={busyKey === `approve-e:${edge.id}`}
                onClick={() =>
                  void runAction(
                    `approve-e:${edge.id}`,
                    () => onReviewEdge(edge.id, 'approve'),
                    `edge:${edge.id}`,
                  )
                }
              >
                确认关系
              </Button>
            )}
            <Popconfirm
              title="驳回此关系？"
              description="驳回后将从画布隐藏，且可在历史驳回中撤销"
              okText="驳回"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() =>
                void runAction(
                  `reject-e:${edge.id}`,
                  () => onReviewEdge(edge.id, 'reject'),
                  `edge:${edge.id}`,
                )
              }
            >
              <Button size="small" danger icon={<StopOutlined />} loading={busyKey === `reject-e:${edge.id}`}>
                驳回关系
              </Button>
            </Popconfirm>
            <Button size="small" icon={<EditOutlined />} onClick={() => onEditEdge(edge)}>
              编辑
            </Button>
            <Button size="small" icon={<RobotOutlined />} onClick={() => onAiReviewEdge(edge)}>
              AI 核对
            </Button>
            <Popconfirm
              title="永久删除此关系？"
              okText="删除"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() => void runAction(`del-e:${edge.id}`, () => onDeleteEdge(edge), `edge:${edge.id}`)}
            >
              <Button size="small" type="text" danger icon={<DeleteOutlined />} />
            </Popconfirm>
          </Space>

          {issueTags.length > 0 && (
            <div className="pano-section-card" style={{ borderColor: '#fde68a', background: '#fffbeb' }}>
              <Space size={[6, 6]} wrap>
                {issueTags.map((t) => (
                  <Tooltip key={t.key} title={t.desc}>
                    <Tag color={t.severity === 'error' ? 'error' : 'warning'} bordered={false} style={{ margin: 0 }}>
                      {t.label}
                    </Tag>
                  </Tooltip>
                ))}
              </Space>
            </div>
          )}

          {edgeProps.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">关系属性</div>
              <Space size={[6, 6]} wrap>
                {edgeProps.map(([k, v]) => (
                  <Tag key={k} bordered={false} style={{ margin: 0, background: '#f1f5f9', color: '#334155' }}>
                    {REL_PROP_LABELS[k] || k}：{String(v)}
                  </Tag>
                ))}
              </Space>
            </div>
          )}

          {/* 原文引句直接外露 */}
          <div className="pano-section-card">
            <div className="pano-section-title">
              <span>依据原文</span>
              {evidence?.docId && (
                <Button
                  type="link"
                  size="small"
                  style={{ padding: 0, height: 'auto', fontSize: 12 }}
                  icon={<FileTextOutlined />}
                  onClick={() =>
                    onOpenSourceView(
                      evidence.docId!,
                      evidence.chunkIndex,
                      evidence.quote,
                      evidence.page,
                      evidence.section,
                    )
                  }
                >
                  查看全文
                </Button>
              )}
            </div>
            {evidence ? (
              <div className="pano-quote-box">
                <div>{evidence.quote}</div>
                <div style={{ marginTop: 6, fontSize: 11.5, color: '#64748b' }}>
                  {edge.doc_title || ''}
                  {evidence.page ? ` · 第 ${evidence.page} 页` : ''}
                  {evidence.section ? ` · ${evidence.section}` : ''}
                </div>
              </div>
            ) : (
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                该关系暂无原文引句
              </Typography.Text>
            )}
          </div>

          {/* 依据边联动：单项标准 + 组合规则原地审批 */}
          {edgeStds.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">联动单项标准 ({edgeStds.length})</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {edgeStds.map((st) => (
                  <div key={st.id} style={{ padding: 10, borderRadius: 8, background: '#fff', border: '1px solid #e2e8f0' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <Typography.Text strong style={{ fontSize: 12.5 }}>
                        {formatJudgmentSummary(st.judgment)}
                      </Typography.Text>
                      <Tag bordered={false} color={st.status === 'active' ? 'green' : 'gold'} style={{ margin: 0 }}>
                        {st.status === 'active' ? '已通过' : '待审'}
                      </Tag>
                    </div>
                    {st.status !== 'active' && (
                      <Space size={6} style={{ marginTop: 8 }}>
                        <Button
                          size="small"
                          type="primary"
                          loading={busyKey === `std-ok:${st.id}`}
                          onClick={() => void runAction(`std-ok:${st.id}`, () => onApproveStandard(st))}
                        >
                          通过标准
                        </Button>
                        <Button
                          size="small"
                          danger
                          loading={busyKey === `std-no:${st.id}`}
                          onClick={() => void runAction(`std-no:${st.id}`, () => onRejectStandard(st))}
                        >
                          不采用
                        </Button>
                      </Space>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {edgeRules.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">联动组合规则 ({edgeRules.length})</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {edgeRules.map((rl) => (
                  <div key={rl.id} style={{ padding: 10, borderRadius: 8, background: '#fff', border: '1px solid #e2e8f0' }}>
                    <div style={{ fontSize: 12.5, fontWeight: 500, color: '#0f172a' }}>
                      {rl.llm_reason || `${rl.disease_name || ''} · ${rl.rule_type}`}
                    </div>
                    {rl.status !== 'active' && (
                      <Space size={6} style={{ marginTop: 8 }}>
                        <Button
                          size="small"
                          type="primary"
                          loading={busyKey === `rl-ok:${rl.id}`}
                          onClick={() => void runAction(`rl-ok:${rl.id}`, () => onApproveRule(rl))}
                        >
                          通过规则
                        </Button>
                        <Button
                          size="small"
                          danger
                          loading={busyKey === `rl-no:${rl.id}`}
                          onClick={() => void runAction(`rl-no:${rl.id}`, () => onRejectRule(rl))}
                        >
                          不采用
                        </Button>
                      </Space>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  // ── 3. 选中单项标准叶子 ───────────────────────────────────────────────────
  if (selection.kind === 'standard') {
    const std = index.standardById.get(selection.id);
    if (!std) {
      return null;
    }
    return (
      <div className="pano-inspector">
        <div className="pano-inspector-head">
          <div>
            <Typography.Text strong style={{ fontSize: 15 }}>
              单项依据标准 · {std.item_name}
            </Typography.Text>
            <div style={{ marginTop: 6 }}>
              <Tag bordered={false} color={std.status === 'active' ? 'green' : 'gold'} style={{ margin: 0 }}>
                {std.status === 'active' ? '已通过' : std.status === 'stale' ? '待重审' : '待审核'}
              </Tag>
            </div>
          </div>
          <Space size={2}>
            <Button type="text" size="small" onClick={() => onSelect({ kind: 'none' })}>
              总览
            </Button>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </Space>
        </div>
        <div className="pano-inspector-body">
          <Space size={8}>
            {std.status !== 'active' && (
              <Button
                type="primary"
                size="small"
                icon={<CheckOutlined />}
                loading={busyKey === `std-ok:${std.id}`}
                onClick={() =>
                  void runAction(`std-ok:${std.id}`, () => onApproveStandard(std), `standard:${std.id}`)
                }
              >
                审核通过
              </Button>
            )}
            <Popconfirm
              title="确认不采用此单项标准？"
              okText="不采用"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() =>
                void runAction(`std-no:${std.id}`, () => onRejectStandard(std), `standard:${std.id}`)
              }
            >
              <Button size="small" danger icon={<StopOutlined />} loading={busyKey === `std-no:${std.id}`}>
                不采用
              </Button>
            </Popconfirm>
          </Space>
          <div className="pano-section-card">
            <div className="pano-section-title">判定口径</div>
            <div style={{ fontSize: 14, fontWeight: 600, color: '#0066cc' }}>
              {formatJudgmentSummary(std.judgment)}
            </div>
            {std.reference_range && (
              <div style={{ marginTop: 6, fontSize: 12, color: '#64748b' }}>参考范围：{std.reference_range}</div>
            )}
          </div>
          {std.evidence_text && (
            <div className="pano-section-card">
              <div className="pano-section-title">原文依据</div>
              <div className="pano-quote-box">{std.evidence_text}</div>
            </div>
          )}
        </div>
      </div>
    );
  }

  // ── 4. 选中组合规则叶子 ───────────────────────────────────────────────────
  if (selection.kind === 'rule') {
    const rule = index.ruleById.get(selection.id);
    if (!rule) return null;
    return (
      <div className="pano-inspector">
        <div className="pano-inspector-head">
          <div>
            <Typography.Text strong style={{ fontSize: 15 }}>
              临床组合规则
            </Typography.Text>
            <div style={{ marginTop: 6 }}>
              <Space size={6}>
                <Tag bordered={false} color={rule.status === 'active' ? 'green' : 'gold'} style={{ margin: 0 }}>
                  {rule.status === 'active' ? '已通过' : rule.status === 'stale' ? '待重审' : '待审核'}
                </Tag>
                <span className="tpl-code">{rule.rule_type}</span>
              </Space>
            </div>
          </div>
          <Space size={2}>
            <Button type="text" size="small" onClick={() => onSelect({ kind: 'none' })}>
              总览
            </Button>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </Space>
        </div>
        <div className="pano-inspector-body">
          <Space size={8}>
            {rule.status !== 'active' && (
              <Button
                type="primary"
                size="small"
                icon={<CheckOutlined />}
                loading={busyKey === `rl-ok:${rule.id}`}
                onClick={() => void runAction(`rl-ok:${rule.id}`, () => onApproveRule(rule), `rule:${rule.id}`)}
              >
                审核通过
              </Button>
            )}
            <Popconfirm
              title="确认不采用此组合规则？"
              okText="不采用"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() => void runAction(`rl-no:${rule.id}`, () => onRejectRule(rule), `rule:${rule.id}`)}
            >
              <Button size="small" danger icon={<StopOutlined />} loading={busyKey === `rl-no:${rule.id}`}>
                不采用
              </Button>
            </Popconfirm>
          </Space>
          {rule.llm_reason && (
            <div className="pano-section-card">
              <div className="pano-section-title">规则说明</div>
              <div style={{ fontSize: 13, lineHeight: 1.65, color: '#0f172a' }}>{rule.llm_reason}</div>
            </div>
          )}
          {rule.evidence_texts?.length > 0 && (
            <div className="pano-section-card">
              <div className="pano-section-title">原文证据</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {rule.evidence_texts.map((txt, i) => (
                  <div key={i} className="pano-quote-box">
                    {txt}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  // ── 5. 选中聚合气泡：展示该分组下的成员清单 ───────────────────────────────
  if (selection.kind === 'cluster') {
    const members = selection.memberIds
      .map((id) => index.nodeById.get(id))
      .filter((x): x is SubgraphNode => Boolean(x));
    return (
      <div className="pano-inspector">
        <div className="pano-inspector-head">
          <div>
            <Typography.Text strong style={{ fontSize: 15 }}>
              {selection.title} ({members.length})
            </Typography.Text>
            <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
              点击下方条目可在画布中定位并查看详情
            </div>
          </div>
          <Space size={2}>
            <Button type="text" size="small" onClick={() => onSelect({ kind: 'none' })}>
              总览
            </Button>
            <Button type="text" size="small" icon={<CloseOutlined />} onClick={onClosePanel} />
          </Space>
        </div>
        <div className="pano-inspector-body">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {members.map((m) => {
              const vis = getNodeVisual(m.label);
              const children = countExpandableChildren(index, m.id);
              return (
                <div
                  key={m.id}
                  className="pano-queue-item"
                  style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}
                  onClick={() => {
                    onSelect({ kind: 'node', id: m.id });
                    onFocusItem({ kind: 'node', id: m.id, anchorNodeId: m.id });
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span className="pano-legend-dot" style={{ background: vis.color }} />
                      <Typography.Text strong ellipsis style={{ fontSize: 13 }}>
                        {m.name}
                      </Typography.Text>
                    </div>
                    <div style={{ fontSize: 11.5, color: '#64748b', marginTop: 2 }}>
                      {vis.shortName}
                      {m.code ? ` · ${m.code}` : ''}
                      {children > 0 ? ` · 下级 +${children}` : ''}
                    </div>
                  </div>
                  {m.has_hard_issue ? (
                    <Tag bordered={false} color="gold" style={{ margin: 0, flexShrink: 0 }}>
                      待审
                    </Tag>
                  ) : (
                    <RightOutlined style={{ color: '#cbd5e1', fontSize: 11 }} />
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    );
  }

  // ── 6. 默认态（未选中任何元素）：全景 KPI + 待审快捷队列 ──────────────────
  const sum = subgraph.summary;
  const codedPct = sum.coded_rate != null ? `${Math.round(sum.coded_rate * 100)}%` : '—';

  return (
    <div className="pano-inspector">
      <div className="pano-inspector-head">
        <div>
          <Typography.Text strong style={{ fontSize: 15, color: '#0f172a' }}>
            病种全景审核台
          </Typography.Text>
          <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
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
                  +{sum.hop2plus_nodes} 深层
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
                  +{sum.hop2plus_edges} 深层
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
                    <Typography.Text strong style={{ fontSize: 13, color: '#0f172a' }}>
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
                  <div style={{ fontSize: 11.5, color: '#64748b', marginTop: 3 }}>{item.subtitle}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
