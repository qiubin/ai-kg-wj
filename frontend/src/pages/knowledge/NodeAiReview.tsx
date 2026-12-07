import { CheckCircleOutlined, EditOutlined, FileTextOutlined, NodeIndexOutlined, SaveOutlined, SwapOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { Alert, Button, Checkbox, Empty, Modal, Progress, Segmented, Select, Space, Tabs, Tag, Typography, message } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  aiReviewNode,
  standardizeKgNodes,
  type NodePropertySuggestion,
  type NodeReviewReport,
  type NodeReviewSource,
} from '../../api/knowledge';
import { NodeRelationsAiReview, type RelationSourceOpenArgs } from './NodeRelationsAiReview';
import type { RelatedReviewableNode } from './graph/relatedNodes';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';
import './nodeAiReview.css';

export interface ReviewableNode {
  id: string;
  name?: string;
  doc_id?: string | null;
  documentName?: string;
}

export interface PropertyPatchItem {
  key: string;
  label: string;
  action: 'update' | 'add' | 'clear';
  value: string;
}

export interface NodeReviewScope {
  title?: string;
  nodes: ReviewableNode[];
  /** 单节点模式下默认打开的审核页签 */
  initialTab?: 'properties' | 'relations' | 'related_nodes';
  /** 单节点模式下的关联节点列表（用于「关联节点审核」页签） */
  relatedNodes?: RelatedReviewableNode[];
  /** 关联节点审核初始范围 */
  initialRelatedScope?: 'all' | 'issues' | 'selected';
  /** 关联节点审核初始类别筛选 */
  initialRelatedLabel?: string;
  /** 关联节点审核显式目标节点 ID（按当前筛选触发时） */
  targetRelatedNodeIds?: string[];
  /** 关联节点显式范围展示文案 */
  relatedScopeLabel?: string;
  /** 关系审核初始范围 */
  initialRelScope?: 'issues' | 'all' | 'selected';
  /** 关系审核显式目标关系 ID（单条或当前筛选） */
  targetRelIds?: string[];
  /** 显式目标范围展示文案 */
  relScopeLabel?: string;
  /** 可选关系类型列表（供关系审核下拉筛选） */
  relationTypeOptions?: { value: string; label: string }[];
  /** 打开后是否自动触发当前页签审核 */
  autoStart?: boolean;
}

type Result = { report: NodeReviewReport } | { error: string };

const assessment = {
  needs_revision: { label: '建议修订', color: 'orange' },
  insufficient_evidence: { label: '证据不足', color: 'gold' },
  no_obvious_issue: { label: '未见明显问题', color: 'cyan' },
} as const;

const PROP_ACTION_META: Record<NodePropertySuggestion['action'], { label: string; color: string; border: string }> = {
  update: { label: '建议修订', color: 'warning', border: '#fde68a' },
  add: { label: '建议补充', color: 'cyan', border: '#a5f3fc' },
  clear: { label: '建议清空', color: 'error', border: '#fecdd3' },
  keep: { label: '已准确', color: 'success', border: '#e2e8f0' },
};

function status(result?: Result, running?: boolean) {
  if (running) return { label: '审核中', color: 'processing' };
  if (!result) return { label: '待审核', color: 'default' };
  return 'error' in result ? { label: '失败', color: 'error' } : assessment[result.report.assessment];
}

function errorDetail(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  return typeof detail === 'string' ? detail : '暂时无法获取审核结果，请稍后重试。';
}

function ReviewReport({
  node,
  report,
  onOpenSource,
  onFillFormProperties,
  onSaveNodeProperties,
  onNodeStandardized,
}: {
  node: ReviewableNode;
  report: NodeReviewReport;
  onOpenSource?: (source: NodeReviewSource) => void;
  onFillFormProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => void;
  onSaveNodeProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => Promise<void> | void;
  onNodeStandardized?: () => Promise<void> | void;
}) {
  const lookup = report.lookup;
  const candidates = lookup?.candidates || [];
  const sourceCount = report.sources.length;
  const fieldLabels = report.field_labels || {};
  const labelFor = (field: string) => fieldLabels[field] || field;

  const [standardizing, setStandardizing] = useState(false);
  const [standardizedDone, setStandardizedDone] = useState(false);
  const stdHint = report.standardization;

  const suggestions = useMemo(() => report.property_suggestions || [], [report.property_suggestions]);
  const actionable = useMemo(
    () => suggestions.filter((s) => s.action !== 'keep'),
    [suggestions],
  );
  const [checkedKeys, setCheckedKeys] = useState<Set<string>>(
    () => new Set(actionable.map((s) => s.key)),
  );
  const [savingProps, setSavingProps] = useState(false);
  const [appliedKeys, setAppliedKeys] = useState<Set<string>>(new Set());

  useEffect(() => {
    setCheckedKeys(new Set(actionable.map((s) => s.key)));
    setAppliedKeys(new Set());
    setStandardizedDone(false);
  }, [actionable, stdHint?.node_id]);

  const handleStandardizeNode = async () => {
    if (!stdHint || standardizing) return;
    setStandardizing(true);
    try {
      const res = await standardizeKgNodes([stdHint.node_id]);
      setStandardizedDone(true);
      const actionMsg = res.merged_nodes > 0
        ? `已将「${stdHint.current_name}」合并到标准节点「${stdHint.target_name} (${stdHint.target_code})」`
        : `已将「${stdHint.current_name}」归一为标准词「${stdHint.target_name} (${stdHint.target_code})」`;
      message.success(actionMsg);
      await onNodeStandardized?.();
    } catch (err) {
      message.error(`按词典归并失败：${errorDetail(err)}`);
    } finally {
      setStandardizing(false);
    }
  };

  const selectedPatches = useMemo<PropertyPatchItem[]>(
    () =>
      actionable
        .filter((s) => checkedKeys.has(s.key) && !appliedKeys.has(s.key))
        .map((s) => ({
          key: s.key,
          label: s.label || labelFor(s.key),
          action: s.action as 'update' | 'add' | 'clear',
          value: s.action === 'clear' ? '' : s.suggested_value,
        })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [actionable, checkedKeys, appliedKeys, fieldLabels],
  );

  const toggleKey = (key: string, checked: boolean) => {
    setCheckedKeys((prev) => {
      const next = new Set(prev);
      if (checked) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  const handleSaveSelected = async () => {
    if (!onSaveNodeProperties || !selectedPatches.length || savingProps) return;
    setSavingProps(true);
    try {
      await onSaveNodeProperties(node, selectedPatches);
      const done = new Set(appliedKeys);
      selectedPatches.forEach((p) => done.add(p.key));
      setAppliedKeys(done);
    } finally {
      setSavingProps(false);
    }
  };

  const hasNotes = report.findings.length > 0 || report.missing_information.length > 0;

  return (
    <>
      {stdHint && (
        <div
          style={{
            marginBottom: 12,
            padding: '10px 14px',
            borderRadius: 10,
            background: standardizedDone ? '#F0FDF4' : '#ECFEFF',
            border: `1px solid ${standardizedDone ? '#BBF7D0' : '#A5F3FC'}`,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ fontSize: 13, color: standardizedDone ? '#166534' : '#155E75' }}>
            <SwapOutlined style={{ marginRight: 6 }} />
            <strong>同义词词典命中：</strong>
            「{stdHint.current_name}」→ <b>{stdHint.target_name}</b>（<code>{stdHint.target_code}</code>）
            {stdHint.merge_target_id ? `，将自动合并到已有标准节点「${stdHint.merge_target_name}」` : '，可一键改名为标准词并挂标准码'}
          </div>
          {standardizedDone ? (
            <Tag icon={<CheckCircleOutlined />} color="success" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
              已归一挂码
            </Tag>
          ) : (
            <Button
              size="small"
              type="primary"
              loading={standardizing}
              icon={<SwapOutlined />}
              onClick={() => void handleStandardizeNode()}
            >
              {stdHint.merge_target_id ? '一键合并为标准节点' : '一键归一并挂码'}
            </Button>
          )}
        </div>
      )}
      <p className="node-review-summary">{report.summary}</p>
      <Tabs
        size="small"
        defaultActiveKey={suggestions.length > 0 ? 'diff' : 'findings'}
        items={[
          ...(suggestions.length > 0
            ? [
                {
                  key: 'diff',
                  label: `属性修订对照 (${actionable.length}/${suggestions.length})`,
                  children: (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                      {actionable.length > 0 && (
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            已对齐节点属性中文名，勾选需要采纳的修订项后可回填到表单或直接保存
                          </Typography.Text>
                          <Space size={4}>
                            <Button
                              size="small"
                              type="link"
                              onClick={() =>
                                setCheckedKeys(
                                  new Set(actionable.filter((s) => !appliedKeys.has(s.key)).map((s) => s.key)),
                                )
                              }
                            >
                              全选建议项
                            </Button>
                            <Button size="small" type="link" onClick={() => setCheckedKeys(new Set())}>
                              清空
                            </Button>
                          </Space>
                        </div>
                      )}

                      {suggestions.map((s) => {
                        const meta = PROP_ACTION_META[s.action];
                        const isActionable = s.action !== 'keep';
                        const isApplied = appliedKeys.has(s.key);
                        const displayName = s.label || labelFor(s.key);
                        return (
                          <div
                            key={s.key}
                            style={{
                              padding: '12px 14px',
                              borderRadius: 10,
                              background: isApplied ? '#F8FAFC' : '#FFFFFF',
                              border: `1px solid ${isApplied ? '#CBD5E1' : meta.border}`,
                              opacity: isApplied ? 0.72 : 1,
                            }}
                          >
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                              <Space size={8} wrap>
                                <Checkbox
                                  disabled={!isActionable || isApplied}
                                  checked={isActionable && checkedKeys.has(s.key) && !isApplied}
                                  onChange={(e) => toggleKey(s.key, e.target.checked)}
                                />
                                <Typography.Text strong style={{ fontSize: 13.5, color: '#0F172A' }}>
                                  {displayName}
                                </Typography.Text>
                                <Tag color={meta.color} bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
                                  {meta.label}
                                </Tag>
                                {isApplied && (
                                  <Tag icon={<CheckCircleOutlined />} color="cyan" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
                                    已采纳
                                  </Tag>
                                )}
                              </Space>
                              {onOpenSource && s.evidence && (() => {
                                const matchedSrc =
                                  report.sources.find((src) => src.quote && (src.quote.includes(s.evidence.slice(0, 16)) || s.evidence.includes(src.quote.slice(0, 16))))
                                  || candidates.find((c) => c.quote && (c.quote.includes(s.evidence.slice(0, 16)) || s.evidence.includes(c.quote.slice(0, 16))));
                                return matchedSrc ? (
                                  <Button
                                    size="small"
                                    type="link"
                                    icon={<FileTextOutlined />}
                                    onClick={() => onOpenSource({ ...matchedSrc, quote: s.evidence })}
                                  >
                                    查看原文
                                  </Button>
                                ) : null;
                              })()}
                            </div>

                            {isActionable ? (
                              <div
                                style={{
                                  marginTop: 8,
                                  marginLeft: 24,
                                  display: 'grid',
                                  gridTemplateColumns: '1fr 1fr',
                                  gap: 10,
                                }}
                              >
                                <div
                                  style={{
                                    padding: '8px 10px',
                                    borderRadius: 8,
                                    background: '#F8FAFC',
                                    border: '1px solid #E2E8F0',
                                    fontSize: 12.5,
                                    color: '#64748B',
                                    lineHeight: 1.6,
                                  }}
                                >
                                  <div style={{ fontWeight: 600, marginBottom: 4, color: '#475569' }}>当前值</div>
                                  <div style={{ whiteSpace: 'pre-wrap' }}>{s.current_value || '（空）'}</div>
                                </div>
                                <div
                                  style={{
                                    padding: '8px 10px',
                                    borderRadius: 8,
                                    background: s.action === 'clear' ? '#FFF1F2' : '#F0FDF4',
                                    border: `1px solid ${s.action === 'clear' ? '#FECDD3' : '#BBF7D0'}`,
                                    fontSize: 12.5,
                                    color: s.action === 'clear' ? '#9F1239' : '#0F766E',
                                    lineHeight: 1.6,
                                  }}
                                >
                                  <div style={{ fontWeight: 600, marginBottom: 4 }}>
                                    {s.action === 'clear' ? '建议操作' : 'AI 建议值'}
                                  </div>
                                  <div style={{ whiteSpace: 'pre-wrap' }}>
                                    {s.action === 'clear' ? '清空该属性值（原文不支持）' : s.suggested_value}
                                  </div>
                                </div>
                              </div>
                            ) : (
                              <div style={{ marginTop: 6, marginLeft: 24, fontSize: 12.5, color: '#475569' }}>
                                当前值：{s.current_value || '（空）'}
                              </div>
                            )}

                            {s.reason && (
                              <div style={{ marginTop: 6, marginLeft: 24, fontSize: 12.5, color: '#334155' }}>
                                <strong>说明：</strong>{s.reason}
                              </div>
                            )}
                            {s.evidence && (
                              <blockquote
                                style={{
                                  margin: '6px 0 0 24px',
                                  padding: '6px 10px',
                                  borderLeft: '3px solid #94A3B8',
                                  background: '#F8FAFC',
                                  borderRadius: '0 6px 6px 0',
                                  fontSize: 12,
                                  color: '#475569',
                                  lineHeight: 1.6,
                                }}
                              >
                                {s.evidence}
                              </blockquote>
                            )}
                          </div>
                        );
                      })}

                      {actionable.length > 0 && (onFillFormProperties || onSaveNodeProperties) && (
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
                          <span style={{ fontSize: 12.5, color: '#334155' }}>
                            已勾选 <b>{selectedPatches.length}</b> 项属性修改
                          </span>
                          <Space size={8}>
                            {onFillFormProperties && (
                              <Button
                                icon={<EditOutlined />}
                                disabled={selectedPatches.length === 0}
                                onClick={() => onFillFormProperties(node, selectedPatches)}
                              >
                                回填到表单
                              </Button>
                            )}
                            {onSaveNodeProperties && (
                              <Button
                                type="primary"
                                icon={<SaveOutlined />}
                                loading={savingProps}
                                disabled={selectedPatches.length === 0}
                                onClick={() => void handleSaveSelected()}
                              >
                                采纳并保存 ({selectedPatches.length})
                              </Button>
                            )}
                          </Space>
                        </div>
                      )}
                    </div>
                  ),
                },
              ]
            : []),
          {
            key: 'findings',
            label: `核对意见与依据 (${sourceCount})`,
            children: (
              <div className="node-review-notes">
                <section className="node-review-note">
                  <h4>已保存的原文依据（{sourceCount}）</h4>
                  {!sourceCount && <p className="node-review-summary">当前节点没有可核验的已保存引句，请查看「原文回查」。</p>}
                  {report.sources.map((source, index) => (
                    <div key={index}>
                      <div className="node-review-line">
                        <strong>{labelFor(source.field)}{source.page_no != null ? ` · 第 ${source.page_no} 页` : ''}</strong>
                        {onOpenSource && <Button size="small" type="link" onClick={() => onOpenSource(source)}>查看原文</Button>}
                      </div>
                      <blockquote>{source.quote}</blockquote>
                    </div>
                  ))}
                </section>
                {report.findings.map((finding, index) => (
                  <section key={index} className="node-review-note">
                    <h4>{labelFor(finding.area)}</h4>
                    <p>{finding.problem}</p>
                    {finding.evidence && <blockquote>{finding.evidence}</blockquote>}
                    {finding.suggestion && <p><strong>处理建议</strong>　{finding.suggestion}</p>}
                  </section>
                ))}
                {report.missing_information.length > 0 && (
                  <section className="node-review-note">
                    <h4>待补充信息</h4>
                    <ul>{report.missing_information.map((item, index) => <li key={index}>{item}</li>)}</ul>
                  </section>
                )}
                {!hasNotes && <p className="node-review-placeholder">暂无需复核的问题</p>}
              </div>
            ),
          },
          {
            key: 'lookup',
            label: `原文回查 (${candidates.length})`,
            children: (
              <div className="node-review-notes">
                <section className="node-review-note">
                  <h4>{lookup?.scope === 'disease' ? '按病种在来源指南内查找' : '按节点名称在来源文档内查找'}</h4>
                  {!!lookup?.terms.length && <p className="node-review-summary">检索词　{lookup.terms.join('、')}</p>}
                  {!candidates.length && <p className="node-review-summary">未找到同时符合关键词和上下文的原文段落。</p>}
                </section>
                {candidates.map(source => (
                  <section key={source.source_id} className="node-review-note">
                    <div className="node-review-line">
                      <h4>{source.matched_term}{source.page_no != null ? ` · 第 ${source.page_no} 页` : ''}</h4>
                      {onOpenSource && <Button size="small" type="link" onClick={() => onOpenSource({
                        ...source, quote: source.supporting_quote || source.quote,
                      })}>查看原文</Button>}
                    </div>
                    {source.section_title && <p className="node-review-summary">{source.section_title}</p>}
                    <blockquote>{source.supporting_quote || source.quote}</blockquote>
                    <div>
                      {source.status === 'supported' ? (
                        <>
                          <strong>AI 建议可支持　</strong>
                          {source.supported_fields.map(field => <Tag key={field} color="cyan">{labelFor(field)}</Tag>)}
                        </>
                      ) : <Tag color="gold">{source.status === 'insufficient' ? '尚不足以支持字段' : '候选段落 · 待人工核对'}</Tag>}
                    </div>
                    {source.note && <p>{source.note}</p>}
                  </section>
                ))}
              </div>
            ),
          },
        ]}
      />
    </>
  );
}

function RelatedNodesAiReview({
  parentNodeName,
  relatedNodes,
  initialScope,
  initialLabel,
  targetNodeIds,
  scopeLabel,
  autoStart = false,
  onOpenSource,
  onFillFormProperties,
  onSaveNodeProperties,
  onNodeStandardized,
  onInspectNode,
}: {
  parentNodeName: string;
  relatedNodes: RelatedReviewableNode[];
  initialScope?: 'all' | 'issues' | 'selected';
  initialLabel?: string;
  targetNodeIds?: string[];
  scopeLabel?: string;
  autoStart?: boolean;
  onOpenSource?: (node: ReviewableNode, source: NodeReviewSource) => void;
  onFillFormProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => void;
  onSaveNodeProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => Promise<void> | void;
  onNodeStandardized?: () => Promise<void> | void;
  onInspectNode?: (node: ReviewableNode) => void;
}) {
  const explicitSet = useMemo(
    () => (targetNodeIds && targetNodeIds.length > 0 ? new Set(targetNodeIds) : null),
    [targetNodeIds],
  );
  const explicitCount = useMemo(
    () => (explicitSet ? relatedNodes.filter((n) => explicitSet.has(n.id)).length : 0),
    [relatedNodes, explicitSet],
  );
  const preIssueCount = useMemo(
    () => relatedNodes.filter((n) => n.hasIssue).length,
    [relatedNodes],
  );

  const [scope, setScope] = useState<'all' | 'issues' | 'selected'>(() => {
    if (explicitCount > 0 && initialScope === 'selected') return 'selected';
    if (initialScope === 'issues') return 'issues';
    if (initialScope === 'all') return 'all';
    return preIssueCount > 0 ? 'issues' : 'all';
  });
  const [labelFilter, setLabelFilter] = useState<string | undefined>(initialLabel);
  const [onlyReviewIssues, setOnlyReviewIssues] = useState(false);
  const [results, setResults] = useState<Record<string, Result>>({});
  const [selectedId, setSelectedId] = useState<string | undefined>(undefined);
  const [workingId, setWorkingId] = useState<string>();
  const [running, setRunning] = useState(false);
  const activeRun = useRef<AbortController | null>(null);
  const runSeqRef = useRef(0);

  const stopRun = () => {
    runSeqRef.current += 1;
    activeRun.current?.abort();
    activeRun.current = null;
    setWorkingId(undefined);
    setRunning(false);
  };

  useEffect(() => () => {
    runSeqRef.current += 1;
    activeRun.current?.abort();
    activeRun.current = null;
  }, []);

  const labelOptions = useMemo(() => {
    const counts = new Map<string, { labelName: string; count: number }>();
    for (const n of relatedNodes) {
      if (!n.label) continue;
      const prev = counts.get(n.label);
      counts.set(n.label, {
        labelName: n.labelName || n.label,
        count: (prev?.count || 0) + 1,
      });
    }
    return [...counts.entries()]
      .sort((a, b) => b[1].count - a[1].count)
      .map(([value, info]) => ({
        value,
        label: `${info.labelName} (${info.count})`,
      }));
  }, [relatedNodes]);

  const scopedNodes = useMemo(() => {
    return relatedNodes.filter((n) => {
      if (scope === 'selected' && explicitSet) return explicitSet.has(n.id);
      if (scope === 'issues' && !n.hasIssue) return false;
      if (labelFilter && n.label !== labelFilter) return false;
      return true;
    });
  }, [relatedNodes, scope, explicitSet, labelFilter]);

  const finished = scopedNodes.filter((node) => results[node.id]).length;
  const failed = scopedNodes.filter((node) => results[node.id] && 'error' in results[node.id]);
  const needsAttention = (node: ReviewableNode) => {
    const res = results[node.id];
    return Boolean(res && ('error' in res || res.report.assessment !== 'no_obvious_issue'));
  };
  const reviewedIssues = scopedNodes.filter(needsAttention);
  const visibleNodes = onlyReviewIssues ? reviewedIssues : scopedNodes;
  const selected = visibleNodes.find((node) => node.id === selectedId) || visibleNodes[0];
  const result = selected && results[selected.id];

  async function runQueue(queue: RelatedReviewableNode[], clearExisting = false) {
    activeRun.current?.abort();
    if (!queue.length) return;
    const request = new AbortController();
    const seq = ++runSeqRef.current;
    activeRun.current = request;
    setRunning(true);
    setOnlyReviewIssues(false);
    if (clearExisting) {
      const clearIds = new Set(queue.map((node) => node.id));
      setResults((previous) => Object.fromEntries(Object.entries(previous).filter(([id]) => !clearIds.has(id))));
    }
    try {
      for (const node of queue) {
        if (request.signal.aborted || runSeqRef.current !== seq) break;
        setWorkingId(node.id);
        setSelectedId((prev) => prev || node.id);
        let next: Result;
        try {
          next = { report: await aiReviewNode(node.id, request.signal) };
        } catch (error) {
          next = { error: errorDetail(error) };
        }
        if (request.signal.aborted || runSeqRef.current !== seq) break;
        setResults((previous) => ({ ...previous, [node.id]: next }));
      }
    } finally {
      if (runSeqRef.current === seq) {
        activeRun.current = null;
        setWorkingId(undefined);
        setRunning(false);
      }
    }
  }

  const runBatch = (mode: 'remaining' | 'retry' | 'all') => {
    const queue =
      mode === 'retry'
        ? failed
        : mode === 'all'
          ? scopedNodes
          : scopedNodes.filter((node) => !results[node.id]);
    void runQueue(queue, mode !== 'remaining');
  };

  useEffect(() => {
    if (!autoStart || scopedNodes.length === 0) return;
    void runQueue(scopedNodes.filter((node) => !results[node.id]), false);
    return () => {
      runSeqRef.current += 1;
      activeRun.current?.abort();
      activeRun.current = null;
      setWorkingId(undefined);
      setRunning(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoStart]);

  if (relatedNodes.length === 0) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={`「${parentNodeName}」暂无关联节点可审核`} />;
  }

  let runLabel = `开始批量审核 (${scopedNodes.length})`;
  if (scopedNodes.length > 0 && finished === scopedNodes.length) runLabel = '重新批量审核';
  else if (finished > 0) runLabel = `继续审核 (${scopedNodes.length - finished})`;

  const scopeOptions = [
    ...(explicitCount > 0
      ? [{ value: 'selected', label: scopeLabel || `当前筛选 (${explicitCount})` }]
      : []),
    { value: 'all', label: `全部 (${relatedNodes.length})` },
    { value: 'issues', label: `仅有问题 (${preIssueCount})` },
  ];

  return (
    <div className="node-review">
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
            disabled={running}
            onChange={(val) => {
              setScope(val as 'all' | 'issues' | 'selected');
              setOnlyReviewIssues(false);
            }}
            options={scopeOptions}
          />
          {scope !== 'selected' && labelOptions.length > 1 && (
            <Select
              size="small"
              allowClear
              showSearch={SEARCHABLE_SELECT}
              disabled={running}
              placeholder="全部节点类别"
              style={{ width: 155 }}
              value={labelFilter}
              onChange={setLabelFilter}
              options={labelOptions}
            />
          )}
        </Space>
        <Space size={8}>
          {!!failed.length && !running && (
            <Button size="small" onClick={() => runBatch('retry')}>
              重试失败项
            </Button>
          )}
          {running ? (
            <Button size="small" onClick={stopRun}>
              停止审核
            </Button>
          ) : (
            <Button
              type="primary"
              size="small"
              icon={<ThunderboltOutlined />}
              disabled={scopedNodes.length === 0}
              onClick={() => runBatch(finished === scopedNodes.length ? 'all' : 'remaining')}
            >
              {runLabel}
            </Button>
          )}
        </Space>
      </div>

      {scopedNodes.length === 0 ? (
        <div style={{ padding: '28px 16px', textAlign: 'center', color: '#64748b', fontSize: 13 }}>
          当前筛选范围内没有关联节点，可切换为「全部」或调整类别筛选
        </div>
      ) : (
        <>
          <div className="node-review-progress" aria-live="polite">
            <span>
              {finished}/{scopedNodes.length} 已处理
              {reviewedIssues.length > 0 ? ` · ${reviewedIssues.length} 条需复核` : ''}
            </span>
            <Progress
              percent={scopedNodes.length ? Math.round((finished * 100) / scopedNodes.length) : 0}
              size="small"
              showInfo={false}
            />
          </div>

          <div className="node-review-layout node-review-batch">
            <aside className="node-review-queue" aria-label="关联节点队列">
              <Segmented
                size="small"
                block
                value={onlyReviewIssues ? 'issues' : 'all'}
                options={[
                  { value: 'all', label: `全部 (${scopedNodes.length})` },
                  { value: 'issues', label: `需复核 (${reviewedIssues.length})` },
                ]}
                onChange={(value) => setOnlyReviewIssues(value === 'issues')}
              />
              <div className="node-review-queue-items">
                {visibleNodes.map((node) => {
                  const itemStatus = status(results[node.id], workingId === node.id);
                  const subtitle = [node.labelName, node.code, node.relationSummary].filter(Boolean).join(' · ');
                  return (
                    <button
                      key={node.id}
                      type="button"
                      className="node-review-queue-item"
                      aria-pressed={selected?.id === node.id}
                      onClick={() => setSelectedId(node.id)}
                    >
                      <strong>{node.name || node.id}</strong>
                      <small>{subtitle || node.documentName}</small>
                      <Space size={4} wrap>
                        <Tag color={itemStatus.color} style={{ marginInlineEnd: 0 }}>
                          {itemStatus.label}
                        </Tag>
                        {!results[node.id] && node.issueLabels && node.issueLabels.length > 0 && (
                          <Tag color="gold" bordered={false} style={{ marginInlineEnd: 0, fontSize: 11 }}>
                            {node.issueLabels[0]}
                          </Tag>
                        )}
                      </Space>
                    </button>
                  );
                })}
                {!visibleNodes.length && <p className="node-review-summary">暂无需复核的关联节点</p>}
              </div>
            </aside>

            <section className="node-review-content" aria-live="off">
              {selected && (
                <div className="node-review-line" style={{ marginBottom: result ? 8 : 0 }}>
                  <Space size={8} wrap>
                    <h3>{selected.name || selected.id}</h3>
                    {selected.labelName && <Tag bordered={false} style={{ marginInlineEnd: 0 }}>{selected.labelName}</Tag>}
                    {selected.code && <span className="tpl-code">{selected.code}</span>}
                    {result && <Tag color={status(result).color} style={{ marginInlineEnd: 0 }}>{status(result).label}</Tag>}
                  </Space>
                  <Space size={6}>
                    {!running && (
                      <Button
                        size="small"
                        onClick={() => void runQueue([selected], Boolean(result))}
                      >
                        {result ? '重审此节点' : '仅审此节点'}
                      </Button>
                    )}
                    {onInspectNode && (
                      <Button
                        size="small"
                        type="link"
                        icon={<NodeIndexOutlined />}
                        onClick={() => onInspectNode(selected)}
                      >
                        打开节点审核
                      </Button>
                    )}
                  </Space>
                </div>
              )}

              {selected && result ? (
                'error' in result ? (
                  <Alert showIcon type="error" message={result.error} />
                ) : (
                  <ReviewReport
                    key={selected.id}
                    node={selected}
                    report={result.report}
                    onOpenSource={onOpenSource ? (source) => onOpenSource(selected, source) : undefined}
                    onFillFormProperties={onFillFormProperties}
                    onSaveNodeProperties={onSaveNodeProperties}
                    onNodeStandardized={onNodeStandardized}
                  />
                )
              ) : (
                <p className="node-review-placeholder">
                  {selected && workingId === selected.id
                    ? `正在对照来源文档核验「${selected.name || selected.id}」的属性并生成修订建议…`
                    : onlyReviewIssues
                      ? '待审核结果生成后可在这里查看'
                      : '点击右上角「开始批量审核」逐条核对关联节点，或点击上方「仅审此节点」单独核验当前节点'}
                </p>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}

function ReviewWorkspace({
  scope,
  onOpenSource,
  onOpenRelSource,
  onFillFormProperties,
  onSaveNodeProperties,
  onRelationsApplied,
  onInspectNode,
}: {
  scope: NodeReviewScope;
  onOpenSource?: (node: ReviewableNode, source: NodeReviewSource) => void;
  onOpenRelSource?: (args: RelationSourceOpenArgs) => void;
  onFillFormProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => void;
  onSaveNodeProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => Promise<void> | void;
  onRelationsApplied?: () => Promise<void> | void;
  onInspectNode?: (node: ReviewableNode) => void;
}) {
  const { nodes } = scope;
  const batch = nodes.length > 1;
  const [activeTab, setActiveTab] = useState<'properties' | 'related_nodes' | 'relations'>(
    !batch && (scope.initialTab === 'relations' || scope.initialTab === 'related_nodes')
      ? scope.initialTab
      : 'properties',
  );
  const [selectedId, setSelectedId] = useState(nodes[0].id);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [results, setResults] = useState<Record<string, Result>>({});
  const [workingId, setWorkingId] = useState<string>();
  const [running, setRunning] = useState(false);
  const activeRun = useRef<AbortController | null>(null);
  const runSeqRef = useRef(0);

  const stopRun = () => {
    runSeqRef.current += 1;
    activeRun.current?.abort();
    activeRun.current = null;
    setWorkingId(undefined);
    setRunning(false);
  };

  useEffect(() => () => {
    runSeqRef.current += 1;
    activeRun.current?.abort();
    activeRun.current = null;
  }, []);

  const finished = nodes.filter(node => results[node.id]).length;
  const failed = nodes.filter(node => results[node.id] && 'error' in results[node.id]);
  const needsAttention = (node: ReviewableNode) => {
    const result = results[node.id];
    return result && ('error' in result || result.report.assessment !== 'no_obvious_issue');
  };
  const issues = nodes.filter(needsAttention);
  const visible = onlyIssues ? issues : nodes;
  const selected = visible.find(node => node.id === selectedId) || visible[0];
  const result = selected && results[selected.id];

  async function run(mode: 'remaining' | 'retry' | 'all') {
    activeRun.current?.abort();
    const queue = mode === 'retry' ? failed : mode === 'all' ? nodes : nodes.filter(node => !results[node.id]);
    if (!queue.length) return;
    const request = new AbortController();
    const seq = ++runSeqRef.current;
    activeRun.current = request;
    setRunning(true);
    setOnlyIssues(false);
    if (mode !== 'remaining') {
      const retryIds = new Set(queue.map(node => node.id));
      setResults(previous => Object.fromEntries(Object.entries(previous).filter(([id]) => !retryIds.has(id))));
    }
    try {
      for (const node of queue) {
        if (request.signal.aborted || runSeqRef.current !== seq) break;
        setWorkingId(node.id);
        let next: Result;
        try {
          next = { report: await aiReviewNode(node.id, request.signal) };
        } catch (error) {
          next = { error: errorDetail(error) };
        }
        if (request.signal.aborted || runSeqRef.current !== seq) break;
        setResults(previous => ({ ...previous, [node.id]: next }));
      }
    } finally {
      if (runSeqRef.current === seq) {
        activeRun.current = null;
        setWorkingId(undefined);
        setRunning(false);
      }
    }
  }

  useEffect(() => {
    if (batch || !scope.autoStart || (scope.initialTab && scope.initialTab !== 'properties') || activeTab !== 'properties') return;
    void run('remaining');
    return () => {
      runSeqRef.current += 1;
      activeRun.current?.abort();
      activeRun.current = null;
      setWorkingId(undefined);
      setRunning(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [batch, scope.autoStart, scope.initialTab, activeTab]);

  let runLabel = batch ? '开始批量审核' : '开始属性审核';
  if (finished === nodes.length) runLabel = batch ? '重新批量审核' : '重新审核';
  else if (finished) runLabel = '继续审核';

  const propertiesWorkspace = (
    <div className="node-review">
      <header className="node-review-header">
        <div>
          <h3>{scope.title || nodes[0].name || '图谱节点'}</h3>
          <p>{batch ? `逐条核对 ${nodes.length} 个节点并回查原文` : '对照全部来源指南核验节点属性，给出可一键采纳的修订建议'}</p>
        </div>
        <div className="node-review-actions">
          {!!failed.length && batch && !running && (
            <Button onClick={() => void run('retry')}>重试失败项</Button>
          )}
          {running ? <Button onClick={stopRun}>停止审核</Button> : (
            <Button type="primary" onClick={() => void run(finished === nodes.length ? 'all' : 'remaining')}>
              {runLabel}
            </Button>
          )}
        </div>
      </header>
      {batch && (
        <div className="node-review-progress" aria-live="polite">
          <span>{finished}/{nodes.length} 已处理{issues.length > 0 ? ` · ${issues.length} 条需复核` : ''}</span>
          <Progress percent={Math.round(finished * 100 / nodes.length)} size="small" showInfo={false} />
        </div>
      )}
      <div className={batch ? 'node-review-layout node-review-batch' : 'node-review-layout'}>
        {batch && (
          <aside className="node-review-queue" aria-label="审核节点">
            <Segmented size="small" block value={onlyIssues ? 'issues' : 'all'}
              options={[{ value: 'all', label: '全部节点' }, { value: 'issues', label: '需复核' }]}
              onChange={value => setOnlyIssues(value === 'issues')}
            />
            <div className="node-review-queue-items">
              {visible.map(node => {
                const itemStatus = status(results[node.id], workingId === node.id);
                return (
                  <button key={node.id} type="button" className="node-review-queue-item"
                    aria-pressed={selected?.id === node.id} onClick={() => setSelectedId(node.id)}>
                    <strong>{node.name || node.id}</strong>
                    <small>{node.documentName}</small>
                    <Tag color={itemStatus.color}>{itemStatus.label}</Tag>
                  </button>
                );
              })}
              {!visible.length && <p className="node-review-summary">暂无需复核的节点</p>}
            </div>
          </aside>
        )}
        <section className="node-review-content" aria-live={batch ? 'off' : 'polite'}>
          {selected && result && (
            <>
              <div className="node-review-line">
                <Space size={8} wrap>
                  {batch && <h3>{selected.name || selected.id}</h3>}
                  <Tag color={status(result).color} style={{ marginInlineEnd: 0 }}>{status(result).label}</Tag>
                </Space>
                {batch && onInspectNode && (
                  <Button
                    size="small"
                    type="link"
                    icon={<NodeIndexOutlined />}
                    onClick={() => onInspectNode(selected)}
                  >
                    打开节点审核
                  </Button>
                )}
              </div>
              {'error' in result ? <Alert showIcon type="error" message={result.error} /> : (
                <ReviewReport
                  key={selected.id}
                  node={selected}
                  report={result.report}
                  onOpenSource={onOpenSource ? source => onOpenSource(selected, source) : undefined}
                  onFillFormProperties={onFillFormProperties}
                  onSaveNodeProperties={onSaveNodeProperties}
                  onNodeStandardized={onRelationsApplied}
                />
              )}
            </>
          )}
          {(!selected || !result) && (
            <p className="node-review-placeholder">
              {selected && workingId === selected.id ? '正在对照来源文档核验节点属性并生成修订建议…'
                : onlyIssues ? '待审核结果生成后可在这里查看' : '点击右上角「开始属性审核」，查看字段级对照修订建议并可一键采纳'}
            </p>
          )}
        </section>
      </div>
    </div>
  );

  if (batch) return propertiesWorkspace;

  const singleNode = nodes[0];
  const relatedNodes = scope.relatedNodes;
  return (
    <Tabs
      activeKey={activeTab}
      onChange={(key) => setActiveTab(key as 'properties' | 'related_nodes' | 'relations')}
      items={[
        {
          key: 'properties',
          label: '属性审核',
          children: propertiesWorkspace,
        },
        ...(relatedNodes !== undefined
          ? [
              {
                key: 'related_nodes',
                label: `关联节点审核 (${relatedNodes.length})`,
                children: (
                  <RelatedNodesAiReview
                    parentNodeName={singleNode.name || singleNode.id}
                    relatedNodes={relatedNodes}
                    initialScope={scope.initialRelatedScope}
                    initialLabel={scope.initialRelatedLabel}
                    targetNodeIds={scope.targetRelatedNodeIds}
                    scopeLabel={scope.relatedScopeLabel}
                    autoStart={Boolean(scope.autoStart && scope.initialTab === 'related_nodes')}
                    onOpenSource={onOpenSource}
                    onFillFormProperties={onFillFormProperties}
                    onSaveNodeProperties={onSaveNodeProperties}
                    onNodeStandardized={onRelationsApplied}
                    onInspectNode={onInspectNode}
                  />
                ),
              },
            ]
          : []),
        {
          key: 'relations',
          label: '关系审核',
          children: (
            <NodeRelationsAiReview
              nodeId={singleNode.id}
              nodeName={singleNode.name || singleNode.id}
              initialScope={scope.initialRelScope}
              targetRelIds={scope.targetRelIds}
              relScopeLabel={scope.relScopeLabel}
              relationTypeOptions={scope.relationTypeOptions}
              autoStart={Boolean(scope.autoStart && scope.initialTab === 'relations')}
              onOpenRelSource={onOpenRelSource}
              onRelationsApplied={onRelationsApplied}
            />
          ),
        },
      ]}
    />
  );
}

export function NodeAiReviewDialog({
  scope,
  onClose,
  onOpenSource,
  onOpenRelSource,
  onFillFormProperties,
  onSaveNodeProperties,
  onRelationsApplied,
  onInspectNode,
}: {
  scope?: NodeReviewScope;
  onClose: () => void;
  onOpenSource?: (node: ReviewableNode, source: NodeReviewSource) => void;
  onOpenRelSource?: (args: RelationSourceOpenArgs) => void;
  onFillFormProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => void;
  onSaveNodeProperties?: (node: ReviewableNode, patches: PropertyPatchItem[]) => Promise<void> | void;
  onRelationsApplied?: () => Promise<void> | void;
  onInspectNode?: (node: ReviewableNode) => void;
}) {
  const batch = (scope?.nodes.length || 0) > 1;
  const hasRelatedNodes = (scope?.relatedNodes?.length || 0) > 0;
  const singleTitle = scope?.nodes[0]?.name ? `AI 审核 · ${scope.nodes[0].name}` : 'AI 审核';
  return (
    <Modal
      title={batch ? '批量 AI 审核' : singleTitle}
      open={Boolean(scope?.nodes.length)}
      zIndex={1200}
      onCancel={onClose}
      footer={null}
      destroyOnClose
      maskClosable={false}
      width={batch || hasRelatedNodes ? 960 : 860}
      styles={{ body: { maxHeight: '76vh', overflowY: 'auto' } }}
    >
      {scope?.nodes.length ? (
        <ReviewWorkspace
          key={`${scope.nodes.map((n) => n.id).join(',')}-${scope.initialTab || 'properties'}-${(scope.targetRelIds || []).join(',')}-${(scope.targetRelatedNodeIds || []).join(',')}-${scope.initialRelatedScope || ''}-${scope.initialRelatedLabel || ''}`}
          scope={scope}
          onOpenSource={onOpenSource}
          onOpenRelSource={onOpenRelSource}
          onFillFormProperties={onFillFormProperties}
          onSaveNodeProperties={onSaveNodeProperties}
          onRelationsApplied={onRelationsApplied}
          onInspectNode={onInspectNode}
        />
      ) : null}
    </Modal>
  );
}
