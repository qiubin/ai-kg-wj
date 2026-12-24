import { QueryBar, useQueryDraft } from '../../../components/QueryBar';
import { Alert, Button, Input, Select, Space, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { SeqTable } from '../../../components/SeqTable';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import { listKgNodeReviewIssues, type KgNodeReviewIssue, type KgNodeRelationshipItem } from '../../../api/knowledge';
import { errorText, extractIssueTags } from './constants';
import { extractRelationEvidence } from './relatedNodes';
import { useReviewViewState } from './reviewViewState';

const targetLabels = {
  node: '当前节点',
  related_node: '关联节点',
  relation: '关联关系',
};

function issueLabel(code: string) {
  if (code === 'pending') return '待确认';
  if (code === 'missing_standard_code') return '缺标准编码';
  if (code === 'multi_doc_conflict') return '属性冲突';
  return extractIssueTags([code])[0]?.label || code;
}

export function PendingReviewSection({
  nodeId,
  refreshKey,
  labelMap,
  onNodeIssue,
  onEditRelation,
  openSourceView,
}: {
  nodeId: string;
  refreshKey: number;
  labelMap: Record<string, string>;
  onNodeIssue: (issue: KgNodeReviewIssue) => void;
  onEditRelation: (relation: KgNodeRelationshipItem) => void;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}) {
  const [query, setQuery] = useReviewViewState<{
    page: number;
    pageSize: number;
    kind?: KgNodeReviewIssue['kind'];
    issue?: string;
    keyword: string;
  }>(`${nodeId}:pending`, { page: 1, pageSize: DEFAULT_TABLE_PAGE_SIZE, keyword: '' });
  const search = useQueryDraft(
    { kind: query.kind, issue: query.issue, keyword: query.keyword },
    { kind: undefined, issue: undefined, keyword: '' },
    next => setQuery(current => ({ ...current, ...next, keyword: next.keyword.trim(), page: 1 })),
  );
  const [data, setData] = useState<Awaited<ReturnType<typeof listKgNodeReviewIssues>>>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    listKgNodeReviewIssues(nodeId, {
      page: query.page,
      page_size: query.pageSize,
      kind: query.kind,
      issue: query.issue,
      keyword: query.keyword || undefined,
    }, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        const lastPage = Math.max(1, Math.ceil(result.total / query.pageSize));
        if (query.page > lastPage) {
          setQuery((current) => ({ ...current, page: lastPage }));
          return;
        }
        setData(result);
        setLoading(false);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setError(errorText(err));
        setLoading(false);
      });
    return () => controller.abort();
  }, [nodeId, query, refreshKey, retry, setQuery]);

  return (
    <Space orientation="vertical" size={14} style={{ display: 'flex' }}>
      <QueryBar {...search.bar} loading={loading}>
        <Select<KgNodeReviewIssue['kind']>
          allowClear
          showSearch={SEARCHABLE_SELECT}
          placeholder="全部对象"
          style={{ width: 145 }}
          value={search.draft.kind}
          onChange={(kind) => search.update({ kind, issue: undefined })}
          options={Object.entries(targetLabels).map(([value, label]) => ({ value, label }))}
        />
        <Select
          allowClear
          showSearch={SEARCHABLE_SELECT}
          placeholder="全部问题类型"
          style={{ width: 175 }}
          value={search.draft.issue}
          onChange={(issue) => search.update({ issue })}
          options={(data?.issue_types || []).map((value) => ({ value, label: issueLabel(value) }))}
        />
        <Input
          allowClear
          placeholder="搜索对象、属性或来源"
          value={search.draft.keyword}
          onChange={(event) => search.update({ keyword: event.target.value })}
          style={{ width: 240 }}
        />
      </QueryBar>
      {error && (
        <Alert type="error" showIcon message="加载待处理项失败" description={error}
          action={<Button size="small" onClick={() => setRetry((count) => count + 1)}>重试</Button>} />
      )}
      <SeqTable<KgNodeReviewIssue>
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={error ? [] : data?.items || []}
        locale={{ emptyText: query.kind || query.issue || query.keyword ? '没有匹配的待处理项' : '当前没有待处理项' }}
        pagination={{
          current: query.page,
          pageSize: query.pageSize,
          total: data?.total || 0,
          showSizeChanger: true,
          pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50],
          showTotal: (total) => `共 ${total} 项`,
          onChange: (page, pageSize) => setQuery((current) => ({
            ...current, page: current.pageSize === pageSize ? page : 1, pageSize,
          })),
        }}
        columns={[
          { title: '对象类型', width: 110, render: (_, row) => targetLabels[row.kind] },
          { title: '涉及对象', render: (_, row) => row.property_key
            ? `${row.name} · ${labelMap[row.property_key] || row.property_key}` : row.name },
          { title: '待处理问题', render: (_, row) => row.issues.map((code) => (
            <Tag key={code} bordered={false} color="gold">{issueLabel(code)}</Tag>
          )) },
          { title: '来源', width: 235, render: (_, row) => {
            const evidence = row.relation ? extractRelationEvidence({ ...row.relation, relation_name: row.relation.relation_display_name }) : null;
            return evidence ? (
              <Button type="link" size="small" onClick={() => openSourceView(
                evidence.docId, evidence.chunkIndex, evidence.quote, evidence.page, evidence.section,
              )}>{row.source || '查看原文'}</Button>
            ) : row.source || '—';
          } },
          { title: '操作', width: 95, render: (_, row) => (
            <Button type="link" size="small" disabled={loading} onClick={() => {
              if (row.relation) onEditRelation(row.relation);
              else onNodeIssue(row);
            }}>去处理</Button>
          ) },
        ]}
      />
    </Space>
  );
}
