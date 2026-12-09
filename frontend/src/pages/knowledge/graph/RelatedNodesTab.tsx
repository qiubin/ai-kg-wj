import { FileTextOutlined, NodeIndexOutlined, RobotOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Input, Segmented, Select, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useMemo, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { SeqTable } from '../../../components/SeqTable';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import {
  listKgNodeRelatedNodes,
  type KgRelatedNodeItem,
  type KgRelatedNodesPage,
} from '../../../api/knowledge';
import type { DocumentItem } from '../../../types';
import { CatPill, DEFAULT_LABEL_MAP, extractIssueTags, type MergeNodeRow } from './constants';
import type { NodeTableRow } from './nodeTableColumns';
import { useReviewViewState } from './reviewViewState';
import { extractMentionEvidence, extractRelationEvidence } from './relatedNodes';

export interface RelatedNodesAiTriggerOptions {
  targetNodeIds: string[];
  scopeLabel: string;
}


/**
 * 审核工作台「关联节点」后端分页紧凑表格。
 * - 每次仅拉取当前页 10~15 条，支持类别胶囊、实质问题筛选、关键词防抖搜索；
 * - 支持勾选同类型重复节点一键合并，点击节点名称直接钻取审核。
 */
export function RelatedNodesTab({
  nodeId,
  selectedNodeName,
  refreshKey,
  docMap,
  labelToNameMap,
  openSourceView,
  onReviewNode,
  onMergeNodes,
  onResolveExamBasis,
  onAiReviewRelatedNodes,
  onAiReviewSingleNode,
}: {
  nodeId: string;
  selectedNodeName: string;
  refreshKey: number;
  docMap: Record<string, DocumentItem>;
  labelToNameMap: Record<string, string>;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  onReviewNode: (nodeId: string, fallbackName?: string) => void;
  onMergeNodes: (candidates: MergeNodeRow[]) => void;
  onResolveExamBasis: (node: NodeTableRow) => void;
  onAiReviewRelatedNodes: (opts: RelatedNodesAiTriggerOptions) => void;
  onAiReviewSingleNode: (node: NodeTableRow) => void;
}) {
  const viewKey = `${nodeId}:related`;
  const [page, setPage] = useReviewViewState(`${viewKey}:page`, 1);
  const [pageSize, setPageSize] = useReviewViewState(`${viewKey}:size`, DEFAULT_TABLE_PAGE_SIZE);
  const [scope, setScope] = useReviewViewState<'all' | 'issues'>(`${viewKey}:scope`, 'all');
  const [labelFilter, setLabelFilter] = useReviewViewState<string | undefined>(`${viewKey}:label`, undefined);
  const [debouncedKeyword, setDebouncedKeyword] = useReviewViewState(`${viewKey}:keyword`, '');
  const [keywordInput, setKeywordInput] = useState(debouncedKeyword);
  const [loading, setLoading] = useState(true);
  const requestKey = JSON.stringify([page, pageSize, scope, labelFilter, debouncedKeyword]);
  const [loaded, setLoaded] = useState<{ key: string; result: KgRelatedNodesPage } | null>(null);
  const data = loaded?.result;
  const pageItems = loaded?.key === requestKey ? loaded.result.items : [];
  const [selectedMap, setSelectedMap] = useState<Record<string, MergeNodeRow>>({});

  useEffect(() => {
    const next = keywordInput.trim();
    if (debouncedKeyword === next) return;
    const timer = window.setTimeout(() => {
      setDebouncedKeyword(next);
      setPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [keywordInput, debouncedKeyword, setDebouncedKeyword, setPage]);

  useEffect(() => {
    setSelectedMap({});
  }, [refreshKey]);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    listKgNodeRelatedNodes(
      nodeId,
      {
        page,
        page_size: pageSize,
        scope,
        label: labelFilter,
        keyword: debouncedKeyword || undefined,
      },
      ctrl.signal,
    )
      .then((res) => {
        if (ctrl.signal.aborted) return;
        const lastPage = Math.max(1, Math.ceil(res.total / pageSize));
        if (page > lastPage) setPage(lastPage);
        else setLoaded({ key: requestKey, result: res });
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        setLoaded(null);
        message.error('加载关联节点失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [nodeId, page, pageSize, scope, labelFilter, debouncedKeyword, refreshKey, requestKey, setPage]);

  const categoryCounts = data?.category_counts || [];
  const labelCn = (lbl: string) => labelToNameMap[lbl] || DEFAULT_LABEL_MAP[lbl] || lbl;

  const selectedCandidates = useMemo(() => Object.values(selectedMap), [selectedMap]);
  const selectedKeys = useMemo(() => Object.keys(selectedMap), [selectedMap]);

  const handleOpenMerge = () => {
    if (selectedCandidates.length < 2) {
      message.warning('请先勾选至少 2 个关联节点');
      return;
    }
    const labels = new Set(selectedCandidates.map((n) => n.label));
    if (labels.size > 1) {
      message.warning('只能合并同类型节点（当前勾选包含多种类别）');
      return;
    }
    onMergeNodes(selectedCandidates);
  };

  const aiNodeIds = selectedKeys.length ? selectedKeys : pageItems.map((item) => item.node.id);
  const aiScopeLabel = `${selectedKeys.length ? '已选' : '本页'} (${aiNodeIds.length} 个)`;

  const columns: ColumnsType<KgRelatedNodeItem> = useMemo(
    () => [
      {
        title: '关联节点',
        dataIndex: ['node', 'name'],
        ellipsis: true,
        render: (_: unknown, entry) => {
          const node = entry.node as NodeTableRow;
          const firstRel = entry.relations[0];
          const docName =
            firstRel?.doc_title
            || (firstRel?.doc_id ? docMap[firstRel.doc_id]?.filename : undefined)
            || (node.doc_id ? docMap[node.doc_id]?.filename : undefined);
          const relEv = firstRel ? extractRelationEvidence(firstRel) : null;
          const mentionEv = extractMentionEvidence(node);
          const ev = relEv || mentionEv;

          return (
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                <Tooltip title={`审核「${node.name}」（改属性 / 补标准码）`}>
                  <Typography.Link
                    strong
                    style={{ fontSize: 13.5, color: '#0E7490' }}
                    ellipsis
                    onClick={() => onReviewNode(node.id, node.name)}
                  >
                    {node.name}
                  </Typography.Link>
                </Tooltip>
                {ev && (
                  <Tooltip title={`定位原文：${ev.quote.slice(0, 60)}${ev.quote.length > 60 ? '…' : ''}`}>
                    <Button
                      type="text"
                      size="small"
                      icon={<FileTextOutlined style={{ color: '#0E7490', fontSize: 12 }} />}
                      style={{ padding: '0 3px', height: 20, flexShrink: 0 }}
                      onClick={() => openSourceView(ev.docId, ev.chunkIndex, ev.quote, ev.page, ev.section)}
                    />
                  </Tooltip>
                )}
              </div>
              {docName && (
                <Typography.Text type="secondary" style={{ fontSize: 11.5, display: 'block' }} ellipsis>
                  {docName}{ev?.page ? ` · 第 ${ev.page} 页` : ''}
                </Typography.Text>
              )}
            </div>
          );
        },
      },
      {
        title: '类别',
        width: 108,
        render: (_, entry) => <CatPill value={entry.node.label} labelMap={labelToNameMap} />,
      },
      {
        title: '标准编码',
        width: 126,
        ellipsis: true,
        render: (_, entry) => {
          if (!entry.code) return <span style={{ color: '#94a3b8', fontSize: 12 }}>—</span>;
          return (
            <Tooltip
              title={
                entry.code_from_dict
                  ? `字典标准编码（${entry.node.dict_name || entry.node.dict_code || '标准字典'}）`
                  : '模板属性编码（未经字典校验）'
              }
            >
              <span className="tpl-code" style={{ color: entry.code_from_dict ? '#0e7490' : '#64748b' }}>
                {entry.code}
              </span>
            </Tooltip>
          );
        },
      },
      {
        title: '挂载关系',
        width: 148,
        render: (_, entry) => {
          const uniq = new Map<string, { dir: string; name: string; code: string }>();
          entry.relations.forEach((r) => {
            const key = `${r.direction}:${r.relation_name}`;
            if (!uniq.has(key)) uniq.set(key, { dir: r.direction, name: r.relation_name, code: r.relation_type });
          });
          const list = [...uniq.values()];
          return (
            <Space size={[4, 4]} wrap>
              {list.slice(0, 2).map((item, idx) => (
                <Tooltip key={idx} title={item.code}>
                  <span style={{ fontSize: 12.5, color: '#334155' }}>
                    <span style={{ color: '#0891B2' }}>{item.dir === 'outbound' ? '→' : '←'}</span> {item.name}
                  </span>
                </Tooltip>
              ))}
              {list.length > 2 && (
                <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>+{list.length - 2}</Typography.Text>
              )}
            </Space>
          );
        },
      },
      {
        title: '状态 / 可信度',
        width: 124,
        render: (_, entry) => {
          const dotClass = entry.score >= 60 ? 'tpl-dot-ok' : entry.score >= 30 ? 'tpl-dot-warn' : 'tpl-dot-err';
          return (
            <Space size={8} style={{ fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
              <span className="tpl-meta-item" style={{ color: entry.node.is_synced ? '#0e7490' : '#64748b' }}>
                <span className={`tpl-dot ${entry.node.is_synced ? 'tpl-dot-ok' : 'tpl-dot-muted'}`} />
                <span>{entry.node.is_synced ? '已同步' : '待同步'}</span>
              </span>
              <span className="tpl-meta-item" style={{ color: '#475569' }}>
                <span className={`tpl-dot ${dotClass}`} />
                <span>{entry.score}%</span>
              </span>
            </Space>
          );
        },
      },
      {
        title: '待处理问题',
        width: 150,
        render: (_, entry) => {
          const hardTags = extractIssueTags(entry.hard_issue_flags);
          const softTags = extractIssueTags(entry.soft_hint_flags);
          if (!entry.has_hard_issue && entry.conflict_count === 0) {
            if (softTags.length > 0) {
              return (
                <Tooltip title={`次要提示（非阻断）：${softTags.map((t) => `${t.label}：${t.desc}`).join('；')}`}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {softTags[0].label}{softTags.length > 1 ? ` +${softTags.length - 1}` : ''}
                  </Typography.Text>
                </Tooltip>
              );
            }
            return <span style={{ color: '#94a3b8', fontSize: 12 }}>—</span>;
          }
          return (
            <Space size={[4, 4]} wrap>
              {entry.conflict_count > 0 && (
                <Tooltip title={`多篇文档存在 ${entry.conflict_count} 项属性差异，点「审核」可对比选用`}>
                  <span className="tpl-pill tpl-pill-gold">差异 {entry.conflict_count}</span>
                </Tooltip>
              )}
              {hardTags.slice(0, 2).map((tag) => (
                <Tooltip key={tag.key} title={tag.desc}>
                  <Tag
                    color={tag.severity === 'error' ? 'error' : 'warning'}
                    bordered={false}
                    style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}
                  >
                    {tag.label}
                  </Tag>
                </Tooltip>
              ))}
              {hardTags.length === 0 && entry.conflict_count === 0 && entry.node.status === 'pending' && (
                <Tag color="warning" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}>
                  待确认
                </Tag>
              )}
            </Space>
          );
        },
      },
      {
        title: '操作',
        width: 155,
        align: 'right' as const,
        render: (_, entry) => {
          const node = entry.node as NodeTableRow;
          const canResolveBasis = node.label === 'ExamBasis' && !node.dict_term_code;
          return (
            <Space size={2}>
              <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={() => onReviewNode(node.id, node.name)}>
                审核
              </Button>
              <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={() => onAiReviewSingleNode(node)}>
                AI
              </Button>
              {canResolveBasis && (
                <Button type="link" size="small" style={{ paddingInline: 4, color: '#d97706' }} onClick={() => onResolveExamBasis(node)}>
                  补字典
                </Button>
              )}
            </Space>
          );
        },
      },
    ],
    [docMap, labelToNameMap, onAiReviewSingleNode, onReviewNode, onResolveExamBasis, openSourceView],
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <Space size={8} wrap>
          <Segmented
            size="small"
            value={scope}
            onChange={(val) => {
              setScope(val as 'all' | 'issues');
              setPage(1);
            }}
            options={[
              { value: 'all', label: `全部 (${data?.total_all ?? 0})` },
              { value: 'issues', label: `仅看待处理 (${data?.issue_total ?? 0})` },
            ]}
          />
          <Select
            size="small"
            allowClear
            showSearch={SEARCHABLE_SELECT}
            placeholder="节点类型"
            style={{ width: 155 }}
            value={labelFilter}
            onChange={(value) => {
              setLabelFilter(value);
              setPage(1);
            }}
            options={categoryCounts.map((category) => ({
              value: category.label,
              label: `${labelCn(category.label)} (${category.count})`,
            }))}
          />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
            placeholder="搜索节点名称、编码或关系"
            style={{ width: 220 }}
            value={keywordInput}
            onChange={(e) => setKeywordInput(e.target.value)}
          />
        </Space>

        <Space size={8} wrap>
          {selectedKeys.length >= 2 && (
            <Button size="small" icon={<NodeIndexOutlined />} onClick={handleOpenMerge}>
              合并已选 ({selectedKeys.length})
            </Button>
          )}
          {selectedKeys.length > 0 && (
            <Button size="small" type="text" onClick={() => setSelectedMap({})}>
              清空勾选
            </Button>
          )}
          <Button
            size="small"
            icon={<RobotOutlined />}
            disabled={loading || keywordInput.trim() !== debouncedKeyword || aiNodeIds.length === 0}
            onClick={() => onAiReviewRelatedNodes({
              targetNodeIds: aiNodeIds,
              scopeLabel: aiScopeLabel,
            })}
          >
            AI 审核{aiScopeLabel}
          </Button>
        </Space>
      </div>

      {/* 后端真分页紧凑表格 */}
      <SeqTable<KgRelatedNodeItem>
        className="borderless-table"
        size="small"
        rowKey={(entry) => entry.node.id}
        loading={loading}
        columns={columns}
        dataSource={pageItems}
        rowSelection={{
          selectedRowKeys: selectedKeys,
          preserveSelectedRowKeys: true,
          onChange: (keys, rows) => {
            setSelectedMap((prev) => {
              const next: Record<string, MergeNodeRow> = {};
              const rowById = new Map(rows.filter(Boolean).map((r) => [r.node.id, r.node as MergeNodeRow]));
              for (const k of keys) {
                const sid = String(k);
                const item = rowById.get(sid) || prev[sid];
                if (item) next[sid] = item;
              }
              return next;
            });
          },
        }}
        pagination={{
          current: page,
          pageSize,
          total: data?.total ?? 0,
          showSizeChanger: true,
          pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50],
          showTotal: (t) => `共 ${t} 个关联节点`,
          onChange: (p, ps) => {
            setPage(pageSize === ps ? p : 1);
            setPageSize(ps);
          },
        }}
        locale={{
          emptyText: (data?.total_all ?? 0) === 0
            ? `「${selectedNodeName}」暂无关联节点`
            : '当前筛选条件下暂无匹配的关联节点',
        }}
      />
    </div>
  );
}
