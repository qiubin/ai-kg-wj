import { FileTextOutlined, RightOutlined, RobotOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Input, Segmented, Select, Space, Tag, Tooltip, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type { DocumentItem } from '../../../types';
import { CatPill, DEFAULT_LABEL_MAP, extractIssueTags } from './constants';
import type { NodeTableRow } from './nodeTableColumns';
import {
  extractMentionEvidence,
  extractRelationEvidence,
  type RelatedNodeEntry,
} from './relatedNodes';

export interface RelatedNodesAiTriggerOptions {
  scope: 'all' | 'issues' | 'selected';
  labelFilter?: string;
  targetNodeIds?: string[];
  scopeLabel?: string;
}

export function RelatedNodesTab({
  selectedNodeName,
  entries,
  docMap,
  labelToNameMap,
  overviewOnly,
  openSourceView,
  onDrillNode,
  onResolveExamBasis,
  onAiReviewRelatedNodes,
  onAiReviewSingleNode,
}: {
  selectedNodeName: string;
  entries: RelatedNodeEntry[];
  docMap: Record<string, DocumentItem>;
  labelToNameMap: Record<string, string>;
  overviewOnly?: boolean;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  onDrillNode: (node: NodeTableRow) => void;
  onResolveExamBasis?: (node: NodeTableRow) => void;
  onAiReviewRelatedNodes?: (opts: RelatedNodesAiTriggerOptions) => void;
  onAiReviewSingleNode?: (node: NodeTableRow) => void;
}) {
  const [scopeFilter, setScopeFilter] = useState<'all' | 'issues'>('all');
  const [labelFilter, setLabelFilter] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState('');

  const labelOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const entry of entries) {
      const label = entry.node.label || '';
      if (!label) continue;
      counts.set(label, (counts.get(label) || 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([value, count]) => ({
        value,
        label: `${labelToNameMap[value] || DEFAULT_LABEL_MAP[value] || value} (${count})`,
      }));
  }, [entries, labelToNameMap]);

  const issueTotal = useMemo(
    () => entries.filter((entry) => entry.hasAnyIssue).length,
    [entries],
  );

  const visibleEntries = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return entries.filter((entry) => {
      if (scopeFilter === 'issues' && !entry.hasAnyIssue) return false;
      if (labelFilter && entry.node.label !== labelFilter) return false;
      if (kw) {
        const labelCn = labelToNameMap[entry.node.label] || DEFAULT_LABEL_MAP[entry.node.label] || entry.node.label;
        const hay = [
          entry.node.name,
          entry.code,
          entry.node.label,
          labelCn,
          ...entry.nodeIssues.map((tag) => tag.label),
          ...entry.relations.map((r) => `${r.relation_name} ${r.relation_type}`),
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [entries, scopeFilter, labelFilter, keyword, labelToNameMap]);

  const triggerBatchAiReview = () => {
    if (!onAiReviewRelatedNodes) return;
    if (keyword.trim() && visibleEntries.length > 0) {
      onAiReviewRelatedNodes({
        scope: 'selected',
        targetNodeIds: visibleEntries.map((entry) => entry.node.id),
        scopeLabel: `当前筛选 (${visibleEntries.length} 个)`,
      });
      return;
    }
    if (scopeFilter === 'issues') {
      onAiReviewRelatedNodes({
        scope: 'issues',
        labelFilter,
      });
      return;
    }
    onAiReviewRelatedNodes({
      scope: labelFilter ? 'all' : issueTotal > 0 ? 'issues' : 'all',
      labelFilter,
    });
  };

  return (
    <div style={{ paddingBottom: 24 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
        <Typography.Title level={5} style={{ margin: 0, color: '#0F172A' }}>
          关联节点（{visibleEntries.length}/{entries.length}）
        </Typography.Title>
        {entries.length > 0 && (
          <Space size={8} wrap>
            <Segmented
              size="small"
              value={scopeFilter}
              onChange={(val) => setScopeFilter(val as 'all' | 'issues')}
              options={[
                { value: 'all', label: `全部 (${entries.length})` },
                { value: 'issues', label: `仅看有问题 (${issueTotal})` },
              ]}
            />
            {labelOptions.length > 1 && (
              <Select
                size="small"
                allowClear
                placeholder="按节点类别"
                style={{ width: 155 }}
                value={labelFilter}
                onChange={setLabelFilter}
                options={labelOptions}
              />
            )}
            <Input
              size="small"
              allowClear
              prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
              placeholder="搜索节点、编码或关系"
              style={{ width: 180 }}
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
            {!overviewOnly && onAiReviewRelatedNodes && (
              <Button
                size="small"
                icon={<RobotOutlined />}
                disabled={visibleEntries.length === 0}
                onClick={triggerBatchAiReview}
              >
                AI 审核关联节点
              </Button>
            )}
          </Space>
        )}
      </div>

      {visibleEntries.length === 0 ? (
        <div style={{ background: '#F8FAFC', padding: 28, borderRadius: 10, border: '1px solid #E2E8F0', textAlign: 'center', color: '#94a3b8', fontSize: 13 }}>
          {entries.length === 0 ? `「${selectedNodeName}」暂无关联节点` : '当前筛选条件下没有匹配的关联节点'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {visibleEntries.map((entry) => {
            const { node, relations, nodeIssues, hasNodeIssue, conflictCount, code, codeFromDict, filledPropCount, score } = entry;
            const canResolveBasis = !overviewOnly && node.label === 'ExamBasis' && !node.dict_term_code && Boolean(onResolveExamBasis);
            const dotClass = score >= 60 ? 'tpl-dot-ok' : score >= 30 ? 'tpl-dot-warn' : 'tpl-dot-err';
            const mentionEv = extractMentionEvidence(node);

            return (
              <div
                key={node.id}
                style={{
                  background: '#FFFFFF',
                  padding: '14px 16px',
                  borderRadius: 10,
                  border: `1px solid ${hasNodeIssue ? '#FDE68A' : '#E2E8F0'}`,
                  boxShadow: '0 1px 3px rgba(0,0,0,0.03)',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
                  <Space size={8} wrap align="center" style={{ flex: 1, minWidth: 0 }}>
                    <Tooltip title={`点击进入「${node.name}」节点审核（改属性 / 补标准码）`}>
                      <Typography.Link
                        strong
                        style={{ fontSize: 14, color: '#0E7490' }}
                        onClick={() => onDrillNode(node)}
                      >
                        {node.name}
                      </Typography.Link>
                    </Tooltip>
                    {node.label && <CatPill value={node.label} labelMap={labelToNameMap} />}
                    {code ? (
                      <Tooltip
                        title={
                          codeFromDict
                            ? `字典标准编码（${node.dict_name || node.dict_code || '标准字典'}）`
                            : '模板属性编码（未经字典校验）'
                        }
                      >
                        <span className="tpl-code" style={{ color: codeFromDict ? '#0e7490' : '#64748b' }}>
                          {code}
                        </span>
                      </Tooltip>
                    ) : (
                      <span style={{ color: '#94a3b8', fontSize: 12 }}>无编码</span>
                    )}
                    <span
                      className="tpl-meta-item"
                      style={{ color: node.is_synced ? '#0e7490' : '#64748b', fontSize: 12 }}
                    >
                      <span className={`tpl-dot ${node.is_synced ? 'tpl-dot-ok' : 'tpl-dot-muted'}`} />
                      <span>{node.is_synced ? '已同步' : '待同步'}</span>
                    </span>
                    <Tooltip title={`抽取可信度：${score}%${filledPropCount > 0 ? ` · 已填 ${filledPropCount} 项属性` : ''}`}>
                      <span className="tpl-meta-item" style={{ fontVariantNumeric: 'tabular-nums', fontSize: 12, color: '#334155' }}>
                        <span className={`tpl-dot ${dotClass}`} />
                        <span>{score}%</span>
                      </span>
                    </Tooltip>
                    {filledPropCount > 0 && (
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {filledPropCount}项属性
                      </Typography.Text>
                    )}
                    {mentionEv && (
                      <Tooltip title={`点击定位原文：${mentionEv.quote.slice(0, 60)}${mentionEv.quote.length > 60 ? '…' : ''}`}>
                        <Button
                          type="text"
                          size="small"
                          icon={<FileTextOutlined style={{ color: '#0e7490', fontSize: 12.5 }} />}
                          style={{ padding: '0 4px', height: 20 }}
                          onClick={() =>
                            openSourceView(
                              mentionEv.docId,
                              mentionEv.chunkIndex,
                              mentionEv.quote,
                              mentionEv.page,
                              mentionEv.section,
                            )
                          }
                        />
                      </Tooltip>
                    )}
                    {conflictCount > 0 && (
                      <Tooltip title={`多篇文档存在 ${conflictCount} 项属性差异，点「审核」可对比选用`}>
                        <span className="tpl-pill tpl-pill-gold">差异 {conflictCount}</span>
                      </Tooltip>
                    )}
                    {hasNodeIssue && (nodeIssues.length > 0 ? (
                      nodeIssues.slice(0, 3).map((tag) => (
                        <Tooltip key={tag.key} title={tag.desc}>
                          <Tag
                            color={tag.severity === 'error' ? 'error' : 'warning'}
                            bordered={false}
                            style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}
                          >
                            {tag.label}
                          </Tag>
                        </Tooltip>
                      ))
                    ) : (
                      <Tag color="warning" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}>
                        需核对
                      </Tag>
                    ))}
                  </Space>

                  <Space size={4} style={{ flexShrink: 0 }}>
                    <Button
                      type="link"
                      size="small"
                      style={{ paddingInline: 4 }}
                      onClick={() => onDrillNode(node)}
                    >
                      审核 <RightOutlined style={{ fontSize: 10 }} />
                    </Button>
                    {!overviewOnly && onAiReviewSingleNode && (
                      <Button
                        type="link"
                        size="small"
                        style={{ paddingInline: 4 }}
                        onClick={() => onAiReviewSingleNode(node)}
                      >
                        AI 审核
                      </Button>
                    )}
                    {canResolveBasis && (
                      <Button
                        type="link"
                        size="small"
                        style={{ paddingInline: 4 }}
                        onClick={() => onResolveExamBasis?.(node)}
                      >
                        补字典
                      </Button>
                    )}
                  </Space>
                </div>

                {/* 关联关系摘要 */}
                <div
                  style={{
                    marginTop: 10,
                    paddingTop: 8,
                    borderTop: '1px dashed #E2E8F0',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                  }}
                >
                  {relations.map((rel) => {
                    const relIssues = extractIssueTags(rel.quality_flags);
                    const relHasIssue = rel.status === 'pending' || relIssues.length > 0;
                    const relEv = extractRelationEvidence(rel);
                    const relDocName = rel.doc_title || (rel.doc_id ? docMap[rel.doc_id]?.filename : undefined);
                    return (
                      <div
                        key={rel.id}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          flexWrap: 'wrap',
                          gap: 6,
                          fontSize: 12.5,
                        }}
                      >
                        <Space size={6} wrap>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {rel.direction === 'outbound'
                              ? `${selectedNodeName} —`
                              : `${node.name} —`}
                          </Typography.Text>
                          <Tooltip title={rel.relation_type}>
                            <Typography.Text strong style={{ color: '#0891B2', fontSize: 12.5 }}>
                              {rel.relation_name}
                            </Typography.Text>
                          </Tooltip>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {rel.direction === 'outbound'
                              ? `→ ${node.name}`
                              : `→ ${selectedNodeName}`}
                          </Typography.Text>
                          {relHasIssue && (
                            <Tooltip
                              title={
                                relIssues.length > 0
                                  ? relIssues.map((t) => `${t.label}：${t.desc}`).join('；')
                                  : '该关系待核对'
                              }
                            >
                              <Tag color="gold" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11 }}>
                                关系：{relIssues[0]?.label || '需核对'}
                              </Tag>
                            </Tooltip>
                          )}
                        </Space>
                        <Space size={6}>
                          {relDocName && (
                            <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                              《{relDocName}》
                            </Typography.Text>
                          )}
                          {relEv && (
                            <Button
                              type="link"
                              size="small"
                              style={{ padding: 0, height: 'auto', fontSize: 12 }}
                              onClick={() =>
                                openSourceView(relEv.docId, relEv.chunkIndex, relEv.quote, relEv.page, relEv.section)
                              }
                            >
                              定位原文{relEv.page ? ` (第${relEv.page}页)` : ''}
                            </Button>
                          )}
                        </Space>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
