import {
  CheckOutlined,
  DeploymentUnitOutlined,
  FileTextOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Button, Empty, Popconfirm, Space, Table, Tag, Tooltip, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import {
  extractEdgeEvidence,
  extractNodeEvidence,
  formatJudgmentSummary,
  getNodeVisual,
  type InspectorSelection,
  type SubgraphIndex,
} from './panoramaTypes';

export interface PanoramaTreeRow {
  key: string;
  rowKind: 'group' | 'node' | 'standard' | 'rule';
  entityId: string;
  edgeId?: string;
  name: string;
  label?: string;
  code?: string;
  relationName?: string;
  relBadge?: string;
  quote?: string;
  evidence?: { docId?: string; chunkIndex?: number; quote: string; page?: number; section?: string };
  status?: string;
  hasIssue: boolean;
  issueText?: string;
  depth: number;
  children?: PanoramaTreeRow[];
}

/** 构造同源全景大纲树（完整保留 疾病 → 维度/方案 → 药品/检验/检查 → 用药方案 → 人群 层次） */
export function buildPanoramaTreeRows(
  index: SubgraphIndex,
  onlyPending: boolean,
  searchKeyword: string,
): PanoramaTreeRow[] {
  const kw = searchKeyword.trim().toLowerCase();

  const buildNodeRow = (
    nodeId: string,
    viaEdgeId: string | undefined,
    depth: number,
    ancestors: Set<string>,
  ): PanoramaTreeRow | null => {
    const node = index.nodeById.get(nodeId);
    if (!node) return null;
    const edge = viaEdgeId ? index.edgeById.get(viaEdgeId) : undefined;
    const edgeEv = edge ? extractEdgeEvidence(edge) : null;
    const nodeEv = extractNodeEvidence(node);
    const ev = edgeEv || nodeEv;

    const children: PanoramaTreeRow[] = [];
    const nextAncestors = new Set(ancestors);
    nextAncestors.add(nodeId);

    // 1. 子图内下级实体
    for (const outEdge of index.outEdgesByNode.get(nodeId) || []) {
      if (index.rootSet.has(outEdge.target) || nextAncestors.has(outEdge.target)) continue;
      const childRow = buildNodeRow(outEdge.target, outEdge.id, depth + 1, nextAncestors);
      if (childRow) children.push(childRow);
    }

    // 2. 依据节点下的单项标准
    for (const st of index.standardsByNodeId.get(nodeId) || []) {
      const stPending = st.status === 'pending' || st.status === 'stale';
      const summary = formatJudgmentSummary(st.judgment);
      const hitKw = !kw || summary.toLowerCase().includes(kw) || st.item_name.toLowerCase().includes(kw);
      if ((!onlyPending || stPending) && hitKw) {
        children.push({
          key: `std:${nodeId}:${st.id}`,
          rowKind: 'standard',
          entityId: st.id,
          name: `单项标准：${summary}`,
          label: '__STANDARD__',
          relationName: '判定口径',
          quote: st.evidence_text,
          status: st.status,
          hasIssue: stPending,
          issueText: stPending ? '待审核' : undefined,
          depth: depth + 1,
        });
      }
    }

    // 3. 依据节点关联的组合规则
    for (const rl of index.rulesByNodeId.get(nodeId) || []) {
      const rlPending = rl.status === 'pending' || rl.status === 'stale';
      const title = rl.llm_reason || `${rl.disease_name || ''} · ${rl.rule_type}`;
      const hitKw = !kw || title.toLowerCase().includes(kw);
      if ((!onlyPending || rlPending) && hitKw) {
        children.push({
          key: `rule:${nodeId}:${rl.id}`,
          rowKind: 'rule',
          entityId: rl.id,
          name: `组合规则：${title}`,
          label: '__RULE__',
          relationName: rl.rule_type,
          quote: rl.evidence_texts?.[0],
          status: rl.status,
          hasIssue: rlPending,
          issueText: rlPending ? '待审核' : undefined,
          depth: depth + 1,
        });
      }
    }

    const selfHasIssue = node.has_hard_issue || Boolean(edge?.has_issue);
    const selfHitKw =
      !kw ||
      node.name.toLowerCase().includes(kw) ||
      node.code.toLowerCase().includes(kw) ||
      (edge?.relation_display_name || '').toLowerCase().includes(kw);

    if (onlyPending && !selfHasIssue && children.length === 0) return null;
    if (kw && !selfHitKw && children.length === 0) return null;

    const dir = edge?.properties?.direction || edge?.properties?.polarity;
    const role = edge?.properties?.role;
    const relBadge = [dir, role].filter(Boolean).map(String).join(' · ');

    return {
      key: `n:${viaEdgeId || 'root'}:${nodeId}`,
      rowKind: 'node',
      entityId: nodeId,
      edgeId: viaEdgeId,
      name: node.name,
      label: node.label,
      code: node.code,
      relationName: edge?.relation_display_name,
      relBadge: relBadge || undefined,
      quote: ev?.quote,
      evidence: ev || undefined,
      status: node.status,
      hasIssue: selfHasIssue,
      issueText: node.status === 'pending' ? '节点待审' : edge?.has_issue ? '关系待审' : node.conflict_count > 0 ? `差异 ${node.conflict_count}` : undefined,
      depth,
      children: children.length > 0 ? children : undefined,
    };
  };

  const groups: PanoramaTreeRow[] = [];
  for (const bucket of index.dimensionBuckets) {
    const childRows: PanoramaTreeRow[] = [];
    for (const nid of bucket.nodeIds) {
      // 找到从根疾病连接到此节点的边
      const viaEdge =
        (index.inEdgesByNode.get(nid) || []).find((e) => index.rootSet.has(e.source)) ||
        (index.outEdgesByNode.get(nid) || []).find((e) => index.rootSet.has(e.target));
      const row = buildNodeRow(nid, viaEdge?.id, 1, new Set(index.rootIds));
      if (row) childRows.push(row);
    }
    if (childRows.length === 0) continue;
    groups.push({
      key: `group:${bucket.key}`,
      rowKind: 'group',
      entityId: bucket.key,
      name: `${bucket.meta.label} (${childRows.length})`,
      hasIssue: bucket.pendingCount > 0,
      issueText: bucket.pendingCount > 0 ? `${bucket.pendingCount} 待审` : undefined,
      depth: 0,
      children: childRows,
    });
  }
  return groups;
}

interface PanoramaTreeViewProps {
  index: SubgraphIndex;
  onlyPending: boolean;
  searchKeyword: string;
  onSelect: (sel: InspectorSelection) => void;
  onLocateInGraph: (item: { kind: 'node' | 'edge' | 'standard' | 'rule'; id: string; anchorNodeId?: string }) => void;
  onBatchReviewNodes: (nodeIds: string[], action: 'approve' | 'reject') => void;
  onOpenSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}

export function PanoramaTreeView({
  index,
  onlyPending,
  searchKeyword,
  onSelect,
  onLocateInGraph,
  onBatchReviewNodes,
  onOpenSourceView,
}: PanoramaTreeViewProps) {
  const rows = useMemo(
    () => buildPanoramaTreeRows(index, onlyPending, searchKeyword),
    [index, onlyPending, searchKeyword],
  );

  // 默认展开所有一级维度分组
  const [expandedKeys, setExpandedKeys] = useState<string[]>(() => rows.map((r) => r.key));
  const [selectedRowKeys, setSelectedRowKeys] = useState<string[]>([]);

  const allExpandableKeys = useMemo(() => {
    const keys: string[] = [];
    const walk = (list: PanoramaTreeRow[]) => {
      for (const r of list) {
        if (r.children?.length) {
          keys.push(r.key);
          walk(r.children);
        }
      }
    };
    walk(rows);
    return keys;
  }, [rows]);

  // 根据 rowKey 解析出选中的去重真实节点 ID
  const selectedNodeIds = useMemo(() => {
    const idSet = new Set<string>();
    const map = new Map<string, PanoramaTreeRow>();
    const walk = (list: PanoramaTreeRow[]) => {
      for (const r of list) {
        map.set(r.key, r);
        if (r.children) walk(r.children);
      }
    };
    walk(rows);
    for (const k of selectedRowKeys) {
      const r = map.get(k);
      if (r && r.rowKind === 'node') idSet.add(r.entityId);
    }
    return [...idSet];
  }, [rows, selectedRowKeys]);

  const columns: ColumnsType<PanoramaTreeRow> = useMemo(
    () => [
      {
        title: '知识层级结构（疾病 → 方案 / 维度 → 药品 / 检验 / 检查 → 用药方案）',
        dataIndex: 'name',
        width: 340,
        render: (_: unknown, row) => {
          if (row.rowKind === 'group') {
            return <Typography.Text strong style={{ fontSize: 13.5, color: '#0f172a' }}>{row.name}</Typography.Text>;
          }
          const vis = getNodeVisual(row.label || '');
          return (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, maxWidth: 'calc(100% - 26px)', verticalAlign: 'middle' }}>
              <span className="pano-legend-dot" style={{ background: vis.color }} />
              <Typography.Link
                ellipsis
                title={row.name}
                style={{ color: '#0f172a', fontWeight: 500, fontSize: 13, maxWidth: 210 }}
                onClick={() => {
                  if (row.rowKind === 'node') onSelect({ kind: 'node', id: row.entityId });
                  else if (row.rowKind === 'standard') onSelect({ kind: 'standard', id: row.entityId });
                  else if (row.rowKind === 'rule') onSelect({ kind: 'rule', id: row.entityId });
                }}
              >
                {row.name}
              </Typography.Link>
              <Tag bordered={false} style={{ margin: 0, fontSize: 11, background: '#f1f5f9', color: '#475569', flexShrink: 0 }}>
                {vis.shortName}
              </Tag>
              {row.code && <span className="tpl-code" style={{ flexShrink: 0 }}>{row.code}</span>}
            </span>
          );
        },
      },
      {
        title: '关系与口径',
        width: 175,
        render: (_, row) => {
          if (row.rowKind === 'group') return null;
          return (
            <div style={{ fontSize: 12, color: '#475569' }}>
              <div>{row.relationName || '—'}</div>
              {row.relBadge && <div style={{ fontSize: 11, color: '#0e7490' }}>{row.relBadge}</div>}
            </div>
          );
        },
      },
      {
        title: '原文摘要',
        ellipsis: true,
        render: (_, row) => {
          if (!row.quote) return <span style={{ color: '#cbd5e1', fontSize: 12 }}>—</span>;
          return (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
              <Typography.Text type="secondary" ellipsis={{ tooltip: row.quote }} style={{ fontSize: 12 }}>
                {row.quote}
              </Typography.Text>
              {row.evidence?.docId && (
                <Button
                  type="text"
                  size="small"
                  icon={<FileTextOutlined style={{ color: '#0e7490', fontSize: 12 }} />}
                  style={{ padding: '0 4px', flexShrink: 0 }}
                  onClick={() =>
                    onOpenSourceView(
                      row.evidence!.docId!,
                      row.evidence!.chunkIndex,
                      row.evidence!.quote,
                      row.evidence!.page,
                      row.evidence!.section,
                    )
                  }
                />
              )}
            </div>
          );
        },
      },
      {
        title: '状态',
        width: 105,
        render: (_, row) => {
          if (row.issueText) {
            return (
              <Tag bordered={false} color="gold" style={{ margin: 0, borderRadius: 99, fontSize: 11.5 }}>
                {row.issueText}
              </Tag>
            );
          }
          if (row.rowKind === 'group') {
            return <span style={{ fontSize: 12, color: '#059669' }}>正常</span>;
          }
          return <span style={{ fontSize: 12, color: '#059669' }}>已确认</span>;
        },
      },
      {
        title: '操作',
        width: 115,
        align: 'right',
        render: (_, row) => {
          if (row.rowKind === 'group') return null;
          return (
            <Space size={2}>
              <Tooltip title="在图形画布中定位">
                <Button
                  type="link"
                  size="small"
                  icon={<DeploymentUnitOutlined />}
                  onClick={() => {
                    if (row.rowKind === 'group') return;
                    const kind: 'node' | 'standard' | 'rule' = row.rowKind;
                    onLocateInGraph({
                      kind,
                      id: row.entityId,
                      anchorNodeId: kind === 'node' ? row.entityId : undefined,
                    });
                  }}
                >
                  图谱
                </Button>
              </Tooltip>
            </Space>
          );
        },
      },
    ],
    [onLocateInGraph, onOpenSourceView, onSelect],
  );

  return (
    <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div className="pano-tree-toolbar">
        <Space size={8} wrap>
          <Button size="small" onClick={() => setExpandedKeys(allExpandableKeys)}>
            全部展开
          </Button>
          <Button size="small" onClick={() => setExpandedKeys(rows.map((r) => r.key))}>
            折叠到分组
          </Button>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            共 {rows.length} 个临床维度（支持勾选节点批量确认 / 驳回）
          </Typography.Text>
        </Space>

        {selectedNodeIds.length > 0 && (
          <Space size={8}>
            <Button
              size="small"
              type="primary"
              icon={<CheckOutlined />}
              onClick={() => {
                onBatchReviewNodes(selectedNodeIds, 'approve');
                setSelectedRowKeys([]);
              }}
            >
              批量确认 ({selectedNodeIds.length})
            </Button>
            <Popconfirm
              title={`驳回选中的 ${selectedNodeIds.length} 个节点？`}
              okText="驳回"
              okButtonProps={{ danger: true }}
              cancelText="取消"
              onConfirm={() => {
                onBatchReviewNodes(selectedNodeIds, 'reject');
                setSelectedRowKeys([]);
              }}
            >
              <Button size="small" danger icon={<StopOutlined />}>
                批量驳回 ({selectedNodeIds.length})
              </Button>
            </Popconfirm>
          </Space>
        )}
      </div>

      <div className="pano-tree-wrap">
        <Table<PanoramaTreeRow>
          className="borderless-table"
          size="small"
          rowKey="key"
          columns={columns}
          dataSource={rows}
          pagination={false}
          expandable={{
            expandedRowKeys: expandedKeys,
            onExpandedRowsChange: (keys) => setExpandedKeys(keys.map(String)),
          }}
          rowSelection={{
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys.map(String)),
            getCheckboxProps: (row) => ({ disabled: row.rowKind !== 'node' }),
          }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={onlyPending ? '当前病种没有待审条目' : '暂无匹配的图谱层级数据'}
              />
            ),
          }}
        />
      </div>
    </div>
  );
}
