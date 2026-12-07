import { CheckCircleOutlined, DeleteOutlined, FileTextOutlined, SwapOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { Alert, Button, Checkbox, Empty, Popconfirm, Segmented, Select, Space, Spin, Tag, Tooltip, Typography, message } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  aiReviewNodeRelations,
  kgAiReviewApplyRelations,
  standardizeKgNodes,
  type NodeRelationsReviewReport,
  type RelationReviewItem,
} from '../../api/knowledge';
import { errorText, extractIssueTags } from './graph/constants';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';

const REL_PROP_CN: Record<string, string> = {
  direction: '变化方向',
  polarity: '检查极性',
  role: '依据角色',
  strength: '强度权重',
  evidence_text: '依据原文',
  source_name: '出处章节',
  reference_range: '参考范围',
};

const ACTION_META: Record<RelationReviewItem['action'], { label: string; color: string; bg: string; border: string }> = {
  delete: { label: '建议删除', color: 'error', bg: '#fff1f2', border: '#fecdd3' },
  update: { label: '建议修订', color: 'warning', bg: '#fffbeb', border: '#fde68a' },
  keep: { label: '建议确认', color: 'success', bg: '#f0fdf4', border: '#bbf7d0' },
  uncertain: { label: '存疑待核', color: 'default', bg: '#f8fafc', border: '#e2e8f0' },
};

export interface RelationSourceOpenArgs {
  docId: string;
  chunkIndex?: number;
  quote: string;
  page?: number;
  section?: string;
}

export function NodeRelationsAiReview({
  nodeId,
  nodeName,
  initialScope = 'issues',
  targetRelIds,
  relScopeLabel,
  relationTypeOptions = [],
  autoStart = false,
  onOpenRelSource,
  onRelationsApplied,
}: {
  nodeId: string;
  nodeName: string;
  initialScope?: 'issues' | 'all' | 'selected';
  targetRelIds?: string[];
  relScopeLabel?: string;
  relationTypeOptions?: { value: string; label: string }[];
  autoStart?: boolean;
  onOpenRelSource?: (args: RelationSourceOpenArgs) => void;
  onRelationsApplied?: () => Promise<void> | void;
}) {
  const hasExplicitIds = Boolean(targetRelIds && targetRelIds.length > 0);
  const [scope, setScope] = useState<'issues' | 'all' | 'selected'>(
    hasExplicitIds ? 'selected' : initialScope,
  );
  const [relType, setRelType] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [report, setReport] = useState<NodeRelationsReviewReport | null>(null);
  const [items, setItems] = useState<RelationReviewItem[]>([]);
  const [actionFilter, setActionFilter] = useState<'all' | RelationReviewItem['action']>('all');
  const [checkedIds, setCheckedIds] = useState<Set<string>>(new Set());
  const [appliedIds, setAppliedIds] = useState<Set<string>>(new Set());
  const [standardizedNodeIds, setStandardizedNodeIds] = useState<Set<string>>(new Set());
  const [standardizing, setStandardizing] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const runSeqRef = useRef(0);

  const stopReview = () => {
    runSeqRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    setLoading(false);
  };

  useEffect(() => () => {
    runSeqRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  async function runReview(append = false) {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    const seq = ++runSeqRef.current;
    abortRef.current = ctrl;
    setLoading(true);
    setErrorMsg(null);
    const nextOffset = append ? items.length : 0;
    try {
      const res = await aiReviewNodeRelations(
        nodeId,
        {
          ...(scope === 'selected' && targetRelIds?.length ? { rel_ids: targetRelIds } : {}),
          scope,
          relation_type: scope === 'selected' ? undefined : relType,
          offset: nextOffset,
          limit: 20,
        },
        ctrl.signal,
      );
      if (ctrl.signal.aborted || runSeqRef.current !== seq) return;
      setReport(res);
      const mergedItems = append
        ? [
            ...items,
            ...res.items.filter((it) => !items.some((prev) => prev.rel_id === it.rel_id)),
          ]
        : res.items;
      setItems(mergedItems);
      if (!append) {
        setActionFilter('all');
        setAppliedIds(new Set());
      }
      // 默认安全勾选：勾选「建议修订」与待核对项的「建议确认」；「建议删除」和「存疑」不默认勾选，防误删
      setCheckedIds((prev) => {
        const next = append ? new Set(prev) : new Set<string>();
        for (const it of res.items) {
          const needsConfirm = it.current_status === 'pending' || extractIssueTags(it.quality_flags).length > 0;
          if (it.action === 'update' || (it.action === 'keep' && needsConfirm)) {
            next.add(it.rel_id);
          }
        }
        return next;
      });
    } catch (err) {
      if (!ctrl.signal.aborted && runSeqRef.current === seq) {
        setErrorMsg(errorText(err));
      }
    } finally {
      if (runSeqRef.current === seq) {
        abortRef.current = null;
        setLoading(false);
      }
    }
  }

  useEffect(() => {
    if (!autoStart) return;
    void runReview(false);
    return () => {
      runSeqRef.current += 1;
      abortRef.current?.abort();
      abortRef.current = null;
      setLoading(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoStart]);

  const counts = useMemo(() => {
    const c = { all: items.length, delete: 0, update: 0, keep: 0, uncertain: 0 };
    for (const it of items) c[it.action] += 1;
    return c;
  }, [items]);

  const visibleItems = useMemo(
    () => (actionFilter === 'all' ? items : items.filter((it) => it.action === actionFilter)),
    [items, actionFilter],
  );

  const selectedItems = useMemo(
    () => items.filter((it) => checkedIds.has(it.rel_id) && !appliedIds.has(it.rel_id) && it.action !== 'uncertain'),
    [items, checkedIds, appliedIds],
  );
  const selectedDeletes = selectedItems.filter((it) => it.action === 'delete').length;
  const selectedUpdates = selectedItems.filter((it) => it.action === 'update').length;
  const selectedKeeps = selectedItems.filter((it) => it.action === 'keep').length;

  const pendingStdHints = useMemo(() => {
    const map = new Map<string, NonNullable<RelationReviewItem['endpoint_standardization']>>();
    for (const it of items) {
      const h = it.endpoint_standardization;
      if (h && !standardizedNodeIds.has(h.node_id) && !map.has(h.node_id)) {
        map.set(h.node_id, h);
      }
    }
    return [...map.values()];
  }, [items, standardizedNodeIds]);

  const handleStandardizeEndpoints = async (nodeIds: string[]) => {
    const uniq = [...new Set(nodeIds.filter(Boolean))];
    if (!uniq.length || standardizing) return;
    setStandardizing(true);
    try {
      const res = await standardizeKgNodes(uniq);
      setStandardizedNodeIds((prev) => new Set([...prev, ...uniq]));
      const parts = [
        res.updated_nodes ? `归一挂码 ${res.updated_nodes} 个` : '',
        res.merged_nodes ? `合并重复 ${res.merged_nodes} 个` : '',
      ].filter(Boolean);
      message.success(parts.length ? `已按词典完成归并：${parts.join('，')}` : '所选端点已是最新标准词');
      await onRelationsApplied?.();
    } catch (err) {
      message.error(`按词典归并失败：${errorText(err)}`);
    } finally {
      setStandardizing(false);
    }
  };

  const toggleCheck = (relId: string, checked: boolean) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(relId);
      else next.delete(relId);
      return next;
    });
  };

  const applySelected = async () => {
    if (!selectedItems.length || applying) return;
    setApplying(true);
    let okUpdate = 0;
    let okKeep = 0;
    let okDelete = 0;
    let okStd = 0;
    const failed: string[] = [];
    const newlyApplied: string[] = [];
    const stdNodeIdsToRun = new Set<string>();

    try {
      // 一次提交：后端记 AI 血缘；建议删除的改为驳回（可撤销），不物理删除
      const outcome = await kgAiReviewApplyRelations({
        node_id: nodeId,
        items: selectedItems.map((it) => ({
          rel_id: it.rel_id,
          action: it.action,
          reason: it.reason,
          end_node_name: it.end_node_name,
          ...(it.action === 'update'
            ? { properties: { ...it.current_properties, ...it.suggested_properties } }
            : {}),
        })),
      });
      okKeep = outcome.applied.filter((a) => a.action === 'keep').length;
      okUpdate = outcome.applied.filter((a) => a.action === 'update').length;
      okDelete = outcome.rejected;
      const detachedCount = outcome.detached_nodes?.length || 0;
      for (const f of outcome.failed) failed.push(`${f.name || f.rel_id}：${f.error}`);
      const failedIds = new Set(outcome.failed.map((f) => f.rel_id));
      for (const it of selectedItems) {
        if (failedIds.has(it.rel_id)) continue;
        newlyApplied.push(it.rel_id);
        if (it.action !== 'delete' && it.endpoint_standardization && !standardizedNodeIds.has(it.endpoint_standardization.node_id)) {
          stdNodeIdsToRun.add(it.endpoint_standardization.node_id);
        }
      }
      if (stdNodeIdsToRun.size > 0) {
        try {
          const sres = await standardizeKgNodes([...stdNodeIdsToRun]);
          okStd = (sres.updated_nodes || 0) + (sres.merged_nodes || 0);
          setStandardizedNodeIds((prev) => new Set([...prev, ...stdNodeIdsToRun]));
        } catch (err) {
          failed.push(`词典归并：${errorText(err)}`);
        }
      }
      if (newlyApplied.length > 0 || okStd > 0) {
        setAppliedIds((prev) => new Set([...prev, ...newlyApplied]));
        setCheckedIds((prev) => {
          const next = new Set(prev);
          newlyApplied.forEach((id) => next.delete(id));
          return next;
        });
        await onRelationsApplied?.();
      }
      const parts = [
        okKeep ? `确认 ${okKeep} 条` : '',
        okUpdate ? `修订 ${okUpdate} 条` : '',
        okDelete ? `驳回 ${okDelete} 条（可撤销）` : '',
        okStd ? `词典归并 ${okStd} 个端点` : '',
        detachedCount ? `${detachedCount} 个端点节点退回待审` : '',
      ].filter(Boolean);
      if (parts.length > 0) {
        message.success(`已应用关系审核结果：${parts.join('，')}`);
      }
      if (failed.length > 0) {
        message.warning(`有 ${failed.length} 条执行失败：${failed[0]}`);
      }
    } finally {
      setApplying(false);
    }
  };

  const scopeOptions = [
    ...(hasExplicitIds
      ? [{ value: 'selected', label: relScopeLabel || `指定关系 (${targetRelIds?.length || 0})` }]
      : []),
    { value: 'issues', label: '仅审有问题关系' },
    { value: 'all', label: '分批审全部关系' },
  ];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* 顶部控制栏 */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 10,
          padding: '12px 14px',
          borderRadius: 10,
          background: '#F8FAFC',
          border: '1px solid #E2E8F0',
        }}
      >
        <Space size={8} wrap>
          <Segmented
            size="small"
            value={scope}
            disabled={loading}
            onChange={(val) => {
              setScope(val as 'issues' | 'all' | 'selected');
              setReport(null);
              setItems([]);
            }}
            options={scopeOptions}
          />
          {scope !== 'selected' && relationTypeOptions.length > 0 && (
            <Select
              size="small"
              allowClear
              showSearch={SEARCHABLE_SELECT}
              disabled={loading}
              placeholder="全部关系类型"
              style={{ width: 150 }}
              value={relType}
              onChange={(val) => setRelType(val)}
              options={relationTypeOptions}
            />
          )}
        </Space>
        <Space size={8}>
          {loading ? (
            <Button size="small" onClick={stopReview}>
              停止审核
            </Button>
          ) : (
            <>
              <Button
                type="primary"
                size="small"
                icon={<ThunderboltOutlined />}
                onClick={() => void runReview(false)}
              >
                {items.length > 0 ? '重新审核' : '开始关系审核'}
              </Button>
              {report?.has_more && (
                <Button size="small" onClick={() => void runReview(true)}>
                  继续审下一批（剩余 {Math.max(0, report.total_in_scope - items.length)} 条）
                </Button>
              )}
            </>
          )}
        </Space>
      </div>

      {errorMsg && <Alert type="error" showIcon message={errorMsg} />}

      {loading && items.length === 0 && (
        <div style={{ padding: '36px 0', textAlign: 'center' }}>
          <Spin tip={`正在对照临床指南原文核验「${nodeName}」的关联关系…`} />
        </div>
      )}

      {!loading && !report && !errorMsg && (
        <div style={{ padding: '28px 16px', textAlign: 'center', color: '#64748b', fontSize: 13 }}>
          点击右上角「开始关系审核」，AI 将逐条核对关系与指南原文，给出「确认 / 修订属性 / 建议删除 / 存疑」建议；所有变更需勾选确认后才生效。
        </div>
      )}

      {report && (
        <>
          {report.summary && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 8,
                background: '#F0F9FF',
                border: '1px solid #BAE6FD',
                fontSize: 13,
                color: '#0C4A6E',
                lineHeight: 1.6,
              }}
            >
              <div>
                <strong>AI 关系审核总结</strong>（已审 {items.length} / 范围共 {report.total_in_scope} 条）：{report.summary}
              </div>
            </div>
          )}

          {pendingStdHints.length > 0 && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 8,
                background: '#ECFEFF',
                border: '1px solid #A5F3FC',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
              }}
            >
              <div style={{ fontSize: 12.5, color: '#155E75' }}>
                <SwapOutlined style={{ marginRight: 6 }} />
                <strong>同义词词典命中 {pendingStdHints.length} 个端点：</strong>
                {pendingStdHints.slice(0, 3).map((h) => `「${h.current_name}」→「${h.target_name} (${h.target_code})」`).join('、')}
                {pendingStdHints.length > 3 ? ' 等' : ''}
              </div>
              <Button
                size="small"
                type="primary"
                loading={standardizing}
                icon={<SwapOutlined />}
                onClick={() => void handleStandardizeEndpoints(pendingStdHints.map((h) => h.node_id))}
              >
                一键归并标准词 ({pendingStdHints.length})
              </Button>
            </div>
          )}

          {items.length > 0 ? (
            <>
              {/* 分类筛选 + 快捷选择 */}
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                <Segmented
                  size="small"
                  value={actionFilter}
                  onChange={(v) => setActionFilter(v as typeof actionFilter)}
                  options={[
                    { value: 'all', label: `全部 (${counts.all})` },
                    { value: 'delete', label: `建议删除 (${counts.delete})` },
                    { value: 'update', label: `建议修订 (${counts.update})` },
                    { value: 'keep', label: `建议确认 (${counts.keep})` },
                    { value: 'uncertain', label: `存疑 (${counts.uncertain})` },
                  ]}
                />
                <Space size={6}>
                  <Button
                    size="small"
                    type="link"
                    onClick={() => {
                      const next = new Set(checkedIds);
                      visibleItems.forEach((it) => {
                        if (it.action !== 'uncertain' && !appliedIds.has(it.rel_id)) next.add(it.rel_id);
                      });
                      setCheckedIds(next);
                    }}
                  >
                    全选当前项
                  </Button>
                  <Button
                    size="small"
                    type="link"
                    onClick={() => setCheckedIds(new Set())}
                  >
                    清空勾选
                  </Button>
                </Space>
              </div>

              {/* 关系对照卡片列表 */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {visibleItems.map((it) => {
                  const meta = ACTION_META[it.action];
                  const isApplied = appliedIds.has(it.rel_id);
                  const canCheck = it.action !== 'uncertain' && !isApplied;
                  const issueTags = extractIssueTags(it.quality_flags);
                  const changedKeys = Object.keys(it.suggested_properties || {});

                  return (
                    <div
                      key={it.rel_id}
                      style={{
                        padding: '12px 14px',
                        borderRadius: 10,
                        background: isApplied ? '#F8FAFC' : '#FFFFFF',
                        border: `1px solid ${isApplied ? '#CBD5E1' : meta.border}`,
                        opacity: isApplied ? 0.72 : 1,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                        <Space size={8} wrap align="center">
                          <Checkbox
                            disabled={!canCheck}
                            checked={checkedIds.has(it.rel_id)}
                            onChange={(e) => toggleCheck(it.rel_id, e.target.checked)}
                          />
                          <Tag color={meta.color} bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontWeight: 600 }}>
                            {meta.label}
                          </Tag>
                          <Typography.Text strong style={{ fontSize: 13.5, color: '#0F172A' }}>
                            {it.start_node_name}
                          </Typography.Text>
                          <Typography.Text style={{ color: '#0891B2', fontSize: 12.5 }}>
                            — {it.relation_name} →
                          </Typography.Text>
                          <Typography.Text strong style={{ fontSize: 13.5, color: '#0F172A' }}>
                            {it.end_node_name}
                          </Typography.Text>
                          {issueTags.map((tag) => (
                            <Tooltip key={tag.key} title={tag.desc}>
                              <Tag bordered={false} color="gold" style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11 }}>
                                原标记：{tag.label}
                              </Tag>
                            </Tooltip>
                          ))}
                          {isApplied && (
                            <Tag icon={<CheckCircleOutlined />} color="cyan" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
                              已应用
                            </Tag>
                          )}
                        </Space>
                        {onOpenRelSource && it.doc_id && (it.evidence || it.chunk_index != null) && (
                          <Button
                            size="small"
                            type="link"
                            icon={<FileTextOutlined />}
                            onClick={() =>
                              onOpenRelSource({
                                docId: it.doc_id,
                                chunkIndex: it.chunk_index ?? undefined,
                                quote: it.evidence || String(it.current_properties?.evidence_text || it.end_node_name),
                                page: it.page_no ?? undefined,
                                section: it.section_title ?? undefined,
                              })
                            }
                          >
                            查看原文{it.page_no != null ? ` (第${it.page_no}页)` : ''}
                          </Button>
                        )}
                      </div>

                      {it.endpoint_standardization && (() => {
                        const h = it.endpoint_standardization;
                        const done = standardizedNodeIds.has(h.node_id);
                        return (
                          <div
                            style={{
                              marginTop: 6,
                              marginLeft: 24,
                              padding: '6px 10px',
                              borderRadius: 8,
                              background: done ? '#F0FDF4' : '#ECFEFF',
                              border: `1px solid ${done ? '#BBF7D0' : '#A5F3FC'}`,
                              display: 'flex',
                              justifyContent: 'space-between',
                              alignItems: 'center',
                              gap: 8,
                              fontSize: 12,
                              color: done ? '#166534' : '#155E75',
                            }}
                          >
                            <span>
                              <SwapOutlined style={{ marginRight: 5 }} />
                              同义词归并：「{h.current_name}」→ <b>{h.target_name}</b>（<code>{h.target_code}</code>）
                              {h.merge_target_id ? ` · 合并至已有「${h.merge_target_name}」` : ''}
                            </span>
                            {done ? (
                              <Tag icon={<CheckCircleOutlined />} color="success" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
                                已归并
                              </Tag>
                            ) : (
                              <Button
                                size="small"
                                type="link"
                                style={{ padding: 0, height: 'auto', fontSize: 12 }}
                                loading={standardizing}
                                onClick={() => void handleStandardizeEndpoints([h.node_id])}
                              >
                                立即归一
                              </Button>
                            )}
                          </div>
                        );
                      })()}

                      {it.reason && (
                        <div style={{ marginTop: 6, marginLeft: 24, fontSize: 12.5, color: '#334155', lineHeight: 1.6 }}>
                          <strong>判断依据：</strong>{it.reason}
                        </div>
                      )}

                      {it.action === 'update' && changedKeys.length > 0 && (
                        <div
                          style={{
                            marginTop: 8,
                            marginLeft: 24,
                            padding: '8px 10px',
                            borderRadius: 8,
                            background: '#FFFBEB',
                            border: '1px solid #FDE68A',
                            fontSize: 12.5,
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 4,
                          }}
                        >
                          {changedKeys.map((k) => {
                            const oldVal = it.current_properties?.[k];
                            const newVal = it.suggested_properties[k];
                            return (
                              <div key={k} style={{ lineHeight: 1.5 }}>
                                <span style={{ fontWeight: 600, color: '#92400E' }}>{REL_PROP_CN[k] || k}：</span>
                                <span style={{ color: '#64748B', textDecoration: oldVal ? 'line-through' : 'none' }}>
                                  {oldVal != null && String(oldVal).trim() ? String(oldVal) : '（空）'}
                                </span>
                                <span style={{ margin: '0 6px', color: '#B45309' }}>→</span>
                                <span style={{ color: '#0F766E', fontWeight: 600 }}>{String(newVal)}</span>
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {it.evidence && (
                        <blockquote
                          style={{
                            margin: '8px 0 0 24px',
                            padding: '6px 10px',
                            borderLeft: '3px solid #94A3B8',
                            background: '#F8FAFC',
                            borderRadius: '0 6px 6px 0',
                            fontSize: 12,
                            color: '#475569',
                            lineHeight: 1.6,
                          }}
                        >
                          {it.evidence}
                        </blockquote>
                      )}
                    </div>
                  );
                })}
              </div>

              {/* 底部批量应用操作栏 */}
              <div
                style={{
                  position: 'sticky',
                  bottom: 0,
                  marginTop: 4,
                  padding: '10px 14px',
                  borderRadius: 10,
                  background: '#FFFFFF',
                  border: '1px solid #CBD5E1',
                  boxShadow: '0 -2px 8px rgba(15, 23, 42, 0.06)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 8,
                }}
              >
                <div style={{ fontSize: 12.5, color: '#334155' }}>
                  {selectedItems.length > 0 ? (
                    <>
                      已选 <b>{selectedItems.length}</b> 条待执行：
                      {selectedKeeps > 0 && <Tag color="success" bordered={false} style={{ marginLeft: 6 }}>确认 {selectedKeeps}</Tag>}
                      {selectedUpdates > 0 && <Tag color="warning" bordered={false} style={{ marginLeft: 4 }}>修订 {selectedUpdates}</Tag>}
                      {selectedDeletes > 0 && <Tag color="error" bordered={false} style={{ marginLeft: 4 }}>删除 {selectedDeletes}</Tag>}
                    </>
                  ) : (
                    <span style={{ color: '#94A3B8' }}>请勾选需要应用的关系审核建议</span>
                  )}
                </div>

                {selectedDeletes > 0 ? (
                  <Popconfirm
                    title={`确认执行已选操作（含删除 ${selectedDeletes} 条关系）？`}
                    description="被删除的误抽关系无法撤销，其余项将按建议修订属性或确认。"
                    okText="确认执行"
                    okButtonProps={{ danger: true }}
                    cancelText="取消"
                    onConfirm={() => void applySelected()}
                  >
                    <Button
                      type="primary"
                      danger
                      icon={<DeleteOutlined />}
                      loading={applying}
                      disabled={selectedItems.length === 0}
                    >
                      应用已选操作 ({selectedItems.length})
                    </Button>
                  </Popconfirm>
                ) : (
                  <Button
                    type="primary"
                    icon={<CheckCircleOutlined />}
                    loading={applying}
                    disabled={selectedItems.length === 0}
                    onClick={() => void applySelected()}
                  >
                    应用已选操作 ({selectedItems.length})
                  </Button>
                )}
              </div>
            </>
          ) : (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前范围内没有可审核的关系" />
          )}
        </>
      )}
    </div>
  );
}
