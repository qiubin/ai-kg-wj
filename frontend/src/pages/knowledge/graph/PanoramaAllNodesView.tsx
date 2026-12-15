import { QueryBar, useQueryDraft } from '../../../components/QueryBar';
import {
  BookOutlined,
  CheckOutlined,
  DeploymentUnitOutlined,
  EditOutlined,
  FileTextOutlined,
  NodeIndexOutlined,
  RobotOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Button, Empty, Input, Popconfirm, Select, Space, Tag, Tooltip, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import type { SubgraphNode } from '../../../api/knowledge';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import { SeqTable } from '../../../components/SeqTable';
import { extractIssueTags } from './constants';
import {
  extractNodeEvidence,
  getNodeVisual,
  type InspectorSelection,
  type SubgraphIndex,
} from './panoramaTypes';

interface PanoramaAllNodesViewProps {
  index: SubgraphIndex;
  onlyPending: boolean;
  initialKeyword: string;
  onResetScope: () => void;
  onSelect: (sel: InspectorSelection) => void;
  onLocateInGraph: (item: { kind: 'node'; id: string; anchorNodeId: string }) => void;
  onEditNodeDrawer: (node: SubgraphNode) => void;
  onResolveExamBasis: (node: SubgraphNode) => void;
  onBatchReviewNodes: (nodeIds: string[], action: 'approve' | 'reject') => void;
  onBatchAiReviewNodes: (nodeIds: string[]) => void;
  onBatchMergeNodes: (nodeIds: string[]) => void;
  onOpenSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}

export function PanoramaAllNodesView({
  index,
  onlyPending,
  initialKeyword,
  onResetScope,
  onSelect,
  onLocateInGraph,
  onEditNodeDrawer,
  onResolveExamBasis,
  onBatchReviewNodes,
  onBatchAiReviewNodes,
  onBatchMergeNodes,
  onOpenSourceView,
}: PanoramaAllNodesViewProps) {
  const [labelFilter, setLabelFilter] = useState<string | undefined>(undefined);
  const [depthFilter, setDepthFilter] = useState<'all' | '1' | 'deep'>('all');
  const [codeFilter, setCodeFilter] = useState<'all' | 'coded' | 'uncoded'>('all');
  const [localKeyword, setLocalKeyword] = useState(initialKeyword);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [page, setPage] = useState(1);
  const search = useQueryDraft(
    { labelFilter, depthFilter, codeFilter, localKeyword },
    { labelFilter: undefined, depthFilter: 'all', codeFilter: 'all', localKeyword: '' },
    (next, reset) => {
      if (reset) onResetScope();
      setLabelFilter(next.labelFilter);
      setDepthFilter(next.depthFilter);
      setCodeFilter(next.codeFilter);
      setLocalKeyword(next.localKeyword);
      setSelectedIds([]);
      setPage(1);
    },
  );

  const allNodes = useMemo(() => {
    const list = [...index.nodeById.values()];
    list.sort((a, b) => {
      if (a.depth !== b.depth && (a.depth === 0 || b.depth === 0)) return a.depth - b.depth;
      if ((a.has_hard_issue ? 0 : 1) !== (b.has_hard_issue ? 0 : 1)) return a.has_hard_issue ? -1 : 1;
      if (a.depth !== b.depth) return a.depth - b.depth;
      return a.name.localeCompare(b.name, 'zh-CN');
    });
    return list;
  }, [index.nodeById]);

  const labelOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const n of allNodes) {
      counts.set(n.label, (counts.get(n.label) || 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([lbl, cnt]) => ({
        value: lbl,
        label: `${getNodeVisual(lbl).shortName} (${cnt})`,
      }));
  }, [allNodes]);

  const effectiveKw = localKeyword.trim().toLowerCase();

  const filteredNodes = useMemo(() => {
    return allNodes.filter((n) => {
      if (onlyPending && !n.has_hard_issue) return false;
      if (labelFilter && n.label !== labelFilter) return false;
      if (depthFilter === '1' && n.depth !== 1) return false;
      if (depthFilter === 'deep' && n.depth < 2) return false;
      if (codeFilter === 'coded' && !n.code) return false;
      if (codeFilter === 'uncoded' && Boolean(n.code)) return false;
      if (effectiveKw) {
        const hay = `${n.name} ${n.code} ${getNodeVisual(n.label).shortName}`.toLowerCase();
        if (!hay.includes(effectiveKw)) return false;
      }
      return true;
    });
  }, [allNodes, onlyPending, labelFilter, depthFilter, codeFilter, effectiveKw]);

  const columns: ColumnsType<SubgraphNode> = useMemo(
    () => [
      {
        title: '状态',
        width: 88,
        render: (_, row) =>
          row.status === 'pending' ? (
            <span className="tpl-meta-item" style={{ color: '#b45309', fontSize: 12.5, whiteSpace: 'nowrap' }}>
              <span className="tpl-dot tpl-dot-warn" />
              待确认
            </span>
          ) : row.is_synced ? (
            <span className="tpl-meta-item" style={{ color: '#0e7490', fontSize: 12.5, whiteSpace: 'nowrap' }}>
              <span className="tpl-dot tpl-dot-ok" />
              已同步
            </span>
          ) : (
            <span className="tpl-meta-item" style={{ color: '#059669', fontSize: 12.5, whiteSpace: 'nowrap' }}>
              <span className="tpl-dot tpl-dot-ok" />
              已确认
            </span>
          ),
      },
      {
        title: '节点名称',
        dataIndex: 'name',
        render: (_: unknown, row) => {
          const vis = getNodeVisual(row.label);
          const ev = extractNodeEvidence(row);
          return (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
              <span className="pano-legend-dot" style={{ background: vis.color }} />
              <Typography.Link
                strong
                ellipsis
                title={row.name}
                style={{ fontSize: 13, color: '#0f172a', maxWidth: 230 }}
                onClick={() => onSelect({ kind: 'node', id: row.id })}
              >
                {row.name}
              </Typography.Link>
              {row.conflict_count > 0 && (
                <Tag color="gold" bordered={false} style={{ margin: 0, fontSize: 11, borderRadius: 99 }}>
                  差异 {row.conflict_count}
                </Tag>
              )}
              {ev?.docId && (
                <Tooltip title={`查看原文：${ev.quote.slice(0, 60)}${ev.quote.length > 60 ? '…' : ''}`}>
                  <Button
                    type="text"
                    size="small"
                    icon={<FileTextOutlined style={{ color: '#0e7490', fontSize: 12 }} />}
                    style={{ padding: '0 3px', height: 20, flexShrink: 0 }}
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenSourceView(ev.docId!, ev.chunkIndex, ev.quote, ev.page, ev.section);
                    }}
                  />
                </Tooltip>
              )}
            </div>
          );
        },
      },
      {
        title: '类别',
        width: 102,
        render: (_, row) => {
          const vis = getNodeVisual(row.label);
          return (
            <Tag bordered={false} style={{ margin: 0, background: '#f1f5f9', color: '#334155', fontSize: 11.5 }}>
              {vis.shortName}
            </Tag>
          );
        },
      },
      {
        title: '层级',
        width: 78,
        render: (_, row) =>
          row.depth === 0 ? (
            <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
              主病种
            </Tag>
          ) : row.depth === 1 ? (
            <span style={{ fontSize: 12, color: '#64748b' }}>1 跳</span>
          ) : (
            <Tag bordered={false} color="blue" style={{ margin: 0, fontSize: 11 }}>
              {row.depth} 跳
            </Tag>
          ),
      },
      {
        title: '标准编码',
        width: 128,
        ellipsis: true,
        render: (_, row) =>
          row.code ? (
            <span className="tpl-code" style={{ color: row.code_from_dict ? '#0e7490' : '#64748b' }}>
              {row.code}
            </span>
          ) : (
            <span style={{ color: '#cbd5e1', fontSize: 12 }}>—</span>
          ),
      },
      {
        title: '挂靠关系 / 问题',
        width: 185,
        render: (_, row) => {
          const hardTags = extractIssueTags(row.hard_issue_flags);
          const inEdges = index.inEdgesByNode.get(row.id) || [];
          const relPreview = [...new Set(inEdges.map((e) => e.relation_display_name))].slice(0, 2).join(' / ');
          return (
            <Space size={[4, 4]} wrap>
              {hardTags.slice(0, 2).map((t) => (
                <Tooltip key={t.key} title={t.desc}>
                  <Tag
                    color={t.severity === 'error' ? 'error' : 'warning'}
                    bordered={false}
                    style={{ margin: 0, fontSize: 11, borderRadius: 99 }}
                  >
                    {t.label}
                  </Tag>
                </Tooltip>
              ))}
              {hardTags.length === 0 && (
                <Typography.Text type="secondary" ellipsis style={{ fontSize: 12, maxWidth: 165 }}>
                  {relPreview || (row.depth === 0 ? '根病种' : '—')}
                </Typography.Text>
              )}
            </Space>
          );
        },
      },
      {
        title: '操作',
        width: 175,
        align: 'right',
        render: (_, row) => {
          const canResolve = row.label === 'ExamBasis' && !row.dict_term_code;
          return (
            <Space size={2} style={{ whiteSpace: 'nowrap' }}>
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 4 }}
                icon={<DeploymentUnitOutlined />}
                onClick={(e) => {
                  e.stopPropagation();
                  onLocateInGraph({ kind: 'node', id: row.id, anchorNodeId: row.id });
                }}
              >
                定位
              </Button>
              <Button
                type="link"
                size="small"
                style={{ paddingInline: 4 }}
                icon={<EditOutlined />}
                onClick={(e) => {
                  e.stopPropagation();
                  onEditNodeDrawer(row);
                }}
              >
                编辑
              </Button>
              {canResolve && (
                <Button
                  type="link"
                  size="small"
                  style={{ paddingInline: 4, color: '#d97706' }}
                  icon={<BookOutlined />}
                  onClick={(e) => {
                    e.stopPropagation();
                    onResolveExamBasis(row);
                  }}
                >
                  补码
                </Button>
              )}
            </Space>
          );
        },
      },
    ],
    [index.inEdgesByNode, onEditNodeDrawer, onLocateInGraph, onOpenSourceView, onResolveExamBasis, onSelect],
  );

  const nonRootSelected = useMemo(
    () => selectedIds.filter((id) => !index.rootSet.has(id)),
    [selectedIds, index.rootSet],
  );

  return (
    <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div className="pano-tree-toolbar">
        <QueryBar {...search.bar} small>
          <Select
            size="small"
            allowClear
            showSearch={SEARCHABLE_SELECT}
            placeholder={`全部类别 (${allNodes.length})`}
            style={{ width: 165 }}
            value={search.draft.labelFilter}
            onChange={value => search.update({ labelFilter: value })}
            options={labelOptions}
          />
          <Select
            size="small"
            showSearch={SEARCHABLE_SELECT}
            style={{ width: 132 }}
            value={search.draft.depthFilter}
            onChange={value => search.update({ depthFilter: value })}
            options={[
              { value: 'all', label: '全部层级' },
              { value: '1', label: '仅 1 跳直连' },
              { value: 'deep', label: '仅多跳 (2~4跳)' },
            ]}
          />
          <Select
            size="small"
            showSearch={SEARCHABLE_SELECT}
            style={{ width: 112 }}
            value={search.draft.codeFilter}
            onChange={value => search.update({ codeFilter: value })}
            options={[
              { value: 'all', label: '全部编码' },
              { value: 'coded', label: '已有编码' },
              { value: 'uncoded', label: '无标准码' },
            ]}
          />
          <Input
            size="small"
            allowClear
            placeholder="筛本病种节点名或编码"
            style={{ width: 180 }}
            value={search.draft.localKeyword}
            onChange={e => search.update({ localKeyword: e.target.value })}
          />
        </QueryBar>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          共 {filteredNodes.length} / {allNodes.length} 个去重节点
        </Typography.Text>

        {!search.dirty && nonRootSelected.length > 0 && (
          <Space size={6} wrap>
            <Button
              size="small"
              type="primary"
              icon={<CheckOutlined />}
              onClick={() => {
                onBatchReviewNodes(nonRootSelected, 'approve');
                setSelectedIds([]);
              }}
            >
              确认 ({nonRootSelected.length})
            </Button>
            <Popconfirm
              title={`驳回选中的 ${nonRootSelected.length} 个节点？`}
              okText="驳回"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() => {
                onBatchReviewNodes(nonRootSelected, 'reject');
                setSelectedIds([]);
              }}
            >
              <Button size="small" danger icon={<StopOutlined />}>
                驳回 ({nonRootSelected.length})
              </Button>
            </Popconfirm>
            <Button
              size="small"
              icon={<RobotOutlined />}
              onClick={() => onBatchAiReviewNodes(nonRootSelected)}
            >
              AI 核对
            </Button>
            {nonRootSelected.length >= 2 && (
              <Button
                size="small"
                icon={<NodeIndexOutlined />}
                onClick={() => onBatchMergeNodes(nonRootSelected)}
              >
                合并
              </Button>
            )}
          </Space>
        )}
      </div>

      <div className="pano-tree-wrap">
        <SeqTable<SubgraphNode>
          className="borderless-table"
          size="small"
          rowKey="id"
          columns={columns}
          dataSource={filteredNodes}
          rowSelection={{
            selectedRowKeys: selectedIds,
            onChange: (keys) => setSelectedIds(keys.map(String)),
            getCheckboxProps: (row) => ({ disabled: index.rootSet.has(row.id) }),
          }}
          onRow={(row) => ({
            onClick: () => onSelect({ kind: 'node', id: row.id }),
            style: { cursor: 'pointer' },
          })}
          pagination={{
            current: page, onChange: setPage,
            defaultPageSize: 30,
            showSizeChanger: true,
            pageSizeOptions: [20, 30, 50, 100],
            showTotal: (t) => `共 ${t} 个节点`,
          }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="当前筛选条件下暂无匹配的病种节点"
              />
            ),
          }}
        />
      </div>
    </div>
  );
}
