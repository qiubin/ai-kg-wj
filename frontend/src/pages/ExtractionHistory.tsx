import { QueryBar, useQueryDraft } from '../components/QueryBar';
import { ReloadOutlined } from '@ant-design/icons';
import { Alert, Button, Descriptions, Drawer, Select, Space, Spin, Tabs, Tag, Tooltip, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { DEFAULT_TABLE_PAGE_SIZE } from '../utils/tablePagination';
import { SEARCHABLE_SELECT } from '../utils/selectSearch';
import { api } from '../api/client';
import { listDocuments } from '../api/documents';
import { getExtractionResult, listExtractionHistory, listKnowledgeTemplates, listTemplateGroups } from '../api/knowledge';
import type { ExtractJob, ExtractionResult } from '../api/knowledge';
import { tableDetailColumn } from '../components/TableDetails';
import { SeqTable } from '../components/SeqTable';
import { buildGraphNodeLabelMap, graphNodeDisplayName } from './knowledge/graph/useGraphMeta';

import { PageHeader } from '../components/PageHeader';
import { jobStatuses, jobSummary } from '../utils/extractionDisplay';

const itemStatuses: Record<string, { label: string; color: string }> = {
  active: { label: '已通过', color: 'success' },
  pending: { label: '待审核', color: 'gold' },
  stale: { label: '待重新确认', color: 'orange' },
  rejected: { label: '已驳回', color: 'default' },
};

function DictionaryCandidateLink({ jobId, docId }: { jobId: string; docId: string }) {
  const [count, setCount] = useState<number>();
  useEffect(() => {
    const request = new AbortController();
    setCount(undefined);
    api.get<{ total: number }>('/dict/candidates', {
      params: { job_id: jobId, doc_id: docId, limit: 1, status: '' }, signal: request.signal,
    }).then(({ data }) => setCount(data.total)).catch(() => {});
    return () => request.abort();
  }, [docId, jobId]);
  return <Link to={`/dict/candidates?${new URLSearchParams({ job_id: jobId, doc_id: docId })}`}>
    {count === undefined ? '查看字典候选' : `本次发现 ${count} 条字典候选`}
  </Link>;
}

function itemStatus(status: string) {
  return <Tag color={itemStatuses[status]?.color}>{itemStatuses[status]?.label || status}</Tag>;
}

function evidenceText(evidence: ExtractionResult['nodes'][number]['evidence']) {
  if (Array.isArray(evidence)) return evidence.join('；');
  const excerpt = evidence?.mention || evidence;
  if (!excerpt?.quote) return '—';
  return excerpt.page_no ? `第 ${excerpt.page_no} 页 · ${excerpt.quote}` : excerpt.quote;
}

function errorMessage(error: unknown) {
  const response = (error as { response?: { data?: { detail?: unknown } } } | null)?.response;
  return typeof response?.data?.detail === 'string' ? response.data.detail : '请稍后刷新重试。';
}

function resultAttributes<Row extends { properties?: Record<string, unknown> }>(rowName: (row: Row) => string) {
  return tableDetailColumn<Row>({
    label: '属性',
    title: row => `属性 · ${rowName(row)}`,
    available: row => Object.keys(row.properties || {}).length > 0,
    content: row => (
      <Descriptions bordered column={1} size="small" items={Object.entries(row.properties || {}).map(([key, value]) => ({
        key,
        label: key,
        children: typeof value === 'object' ? JSON.stringify(value) : String(value ?? ''),
      }))} />
    ),
  });
}

function ResultTabs({ data, nodeLabels }: { data: ExtractionResult; nodeLabels: Record<string, string> }) {
  return (
    <Tabs items={[
      {
        key: 'nodes', label: `图谱节点 (${data.nodes.length})`,
        children: <SeqTable size="small" rowKey="id" pagination={{ defaultPageSize: DEFAULT_TABLE_PAGE_SIZE }} dataSource={data.nodes} columns={[
          { title: '实体', dataIndex: 'name' },
          { title: '类型', dataIndex: 'label', render: (code: string) => graphNodeDisplayName(code, nodeLabels) },
          { title: '状态', dataIndex: 'status', render: itemStatus },
          { title: '原文依据', dataIndex: 'evidence', render: evidenceText },
          resultAttributes<ExtractionResult['nodes'][number]>(row => row.name),
        ]} />,
      },
      {
        key: 'relations', label: `关系 (${data.relations.length})`,
        children: <SeqTable size="small" rowKey="id" pagination={{ defaultPageSize: DEFAULT_TABLE_PAGE_SIZE }} dataSource={data.relations} columns={[
          { title: '起点', dataIndex: 'start_node_name' },
          { title: '关系', render: (_, row) => row.relation_name || row.relation_type },
          { title: '终点', dataIndex: 'end_node_name' },
          { title: '状态', dataIndex: 'status', render: itemStatus },
          { title: '原文依据', dataIndex: 'evidence', render: evidenceText },
          resultAttributes<ExtractionResult['relations'][number]>(row => row.relation_name || row.relation_type),
        ]} />,
      },
      {
        key: 'standards', label: `单项标准 (${data.standards.length})`,
        children: <SeqTable size="small" rowKey="id" pagination={{ defaultPageSize: DEFAULT_TABLE_PAGE_SIZE }} dataSource={data.standards} columns={[
          { title: '病种', dataIndex: 'disease_name' },
          { title: '指标', dataIndex: 'item_name' },
          { title: '判定标准', dataIndex: 'judgment_text' },
          { title: '状态', dataIndex: 'status', render: itemStatus },
          { title: '原文依据', dataIndex: 'evidence_text' },
        ]} />,
      },
      {
        key: 'rules', label: `组合规则 (${data.rules.length})`,
        children: <SeqTable size="small" rowKey="id" pagination={{ defaultPageSize: DEFAULT_TABLE_PAGE_SIZE }} dataSource={data.rules} columns={[
          { title: '病种', dataIndex: 'disease_name' },
          { title: '组合条件', dataIndex: 'condition_text' },
          { title: '状态', dataIndex: 'status', render: itemStatus },
          { title: '原文依据', dataIndex: 'evidence_texts', render: (quotes: string[]) => quotes.join('；') || '—' },
        ]} />,
      },
      ...(data.criteria_review?.length ? [{
        key: 'criteria-review',
        label: `诊断原文复核 (${data.criteria_review.length})`,
        children: (
          <Space orientation="vertical" style={{ width: '100%' }}>
            <Alert type="info" showIcon title="仅供核对当前文档，不参与规则计分与同步"
              description="请核对指南版本、诊断对象及适用人群。摘录按文档展示，不代表当前聚焦病种满足这些条件。" />
            {data.criteria_review.map((passage, index) => (
              <Descriptions bordered column={1} size="small" styles={{ label: { width: 104 } }}
                key={`${passage.chunk_index}-${index}`}
                title={`第 ${passage.page_no || '—'}${passage.page_end && passage.page_end !== passage.page_no ? `–${passage.page_end}` : ''} 页 · 切片 ${passage.chunk_index}`}>
                <Descriptions.Item label="类型">
                  {passage.kind === 'blocked' ? <Tag color="orange">隔离或句子不完整，请查阅原文</Tag>
                    : passage.kind === 'count' ? <Tag>原文要求 {passage.items.length} 项中至少 {passage.minimum} 项</Tag>
                    : <Tag>诊断依据描述</Tag>}
                </Descriptions.Item>
                <Descriptions.Item label={passage.kind === 'blocked' ? '定位片段' : '原文摘录'}>
                  {passage.quote}{passage.kind === 'blocked' ? '…' : ''}
                </Descriptions.Item>
              </Descriptions>
            ))}
          </Space>
        ),
      }] : []),
    ]} />
  );
}

export function ExtractionHistory() {
  const [docNames, setDocNames] = useState<Record<string, string>>({});
  const [templateNames, setTemplateNames] = useState<Record<string, string>>({});
  const [nodeLabels, setNodeLabels] = useState<Record<string, string>>({});
  const [packNames, setPackNames] = useState<Record<string, string>>({});
  const [jobs, setJobs] = useState<ExtractJob[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [docFilter, setDocFilter] = useState<string>();
  const [params, setParams] = useSearchParams();
  const status = params.get('status');
  const statusFilter = status && Object.prototype.hasOwnProperty.call(jobStatuses, status) ? status as ExtractJob['status'] : undefined;
  const search = useQueryDraft({ docFilter, statusFilter }, { docFilter: undefined, statusFilter: undefined }, next => {
    setDocFilter(next.docFilter);
    const updated = new URLSearchParams(params);
    if (next.statusFilter) updated.set('status', next.statusFilter);
    else updated.delete('status');
    setParams(updated, { replace: true });
    setPage(1);
    setRefresh(value => value + 1);
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedJob, setSelectedJob] = useState<ExtractJob>();
  const [resultDocId, setResultDocId] = useState<string>();
  const [result, setResult] = useState<ExtractionResult>();
  const [resultError, setResultError] = useState<string | null>(null);

  useEffect(() => {
    void listDocuments().then(items => setDocNames(Object.fromEntries(items.map(doc => [doc.id, doc.filename])))).catch(() => {});
    void listKnowledgeTemplates().then(items => {
      setTemplateNames(Object.fromEntries(items.map(item => [item.id, item.name])));
      setNodeLabels(buildGraphNodeLabelMap(items.filter(item => item.template_type === 'graph')));
    }).catch(() => {});
    void listTemplateGroups().then(items => setPackNames(Object.fromEntries(items.map(item => [item.id, item.name])))).catch(() => {});
  }, []);

  useEffect(() => {
    const request = new AbortController();
    setLoading(true);
    setError(null);
    listExtractionHistory({ page, page_size: DEFAULT_TABLE_PAGE_SIZE, doc_id: docFilter, status: statusFilter }, request.signal)
      .then(data => {
        if (request.signal.aborted) return;
        setJobs(data.items);
        setTotal(data.total);
      })
      .catch(err => { if (!request.signal.aborted) setError(errorMessage(err)); })
      .finally(() => { if (!request.signal.aborted) setLoading(false); });
    return () => request.abort();
  }, [page, docFilter, statusFilter, refresh]);

  const hasRunningJobs = jobs.some(job => !['success', 'failed'].includes(job.status));
  useEffect(() => {
    if (!hasRunningJobs || loading || error) return;
    const timer = window.setTimeout(() => setRefresh(value => value + 1), 5000);
    return () => window.clearTimeout(timer);
  }, [hasRunningJobs, loading, error]);

  const selectedJobId = selectedJob?.id;
  useEffect(() => {
    if (!selectedJobId || !resultDocId) return;
    const request = new AbortController();
    setResult(undefined);
    setResultError(null);
    getExtractionResult(selectedJobId, resultDocId, request.signal)
      .then(data => { if (!request.signal.aborted) setResult(data); })
      .catch(err => { if (!request.signal.aborted) setResultError(errorMessage(err)); });
    return () => request.abort();
  }, [selectedJobId, resultDocId]);

  const docOptions = useMemo(() => Object.entries(docNames).map(([value, label]) => ({ value, label })), [docNames]);

  function viewResult(job: ExtractJob) {
    const ids = job.doc_ids?.length ? job.doc_ids : [job.doc_id];
    setResult(undefined);
    setResultError(null);
    setSelectedJob(job);
    setResultDocId(docFilter && ids.includes(docFilter) ? docFilter : ids[0]);
  }

  return (
    <div className="tpl-main">
      <PageHeader title="抽取记录" count={total}>
        <Button icon={<ReloadOutlined />} loading={loading} onClick={() => setRefresh(value => value + 1)}>刷新</Button>
      </PageHeader>
      <div className="tpl-toolbar">
        <QueryBar {...search.bar} loading={loading}>
          <Select
            aria-label="来源文档" placeholder="全部文档" allowClear showSearch={SEARCHABLE_SELECT}
            options={docOptions} value={search.draft.docFilter} style={{ width: 280 }}
            onChange={value => search.update({ docFilter: value })}
          />
          <Select
            aria-label="抽取状态" placeholder="全部状态" allowClear showSearch={SEARCHABLE_SELECT} value={search.draft.statusFilter} style={{ width: 150 }}
            options={Object.entries(jobStatuses).map(([value, item]) => ({ value, label: item.label }))}
            onChange={value => search.update({ statusFilter: value })}
          />
        </QueryBar>
      </div>
      <div className="tpl-table-wrap">
        {error && <Alert showIcon type="error" title="无法加载抽取记录" description={error} />}
        <SeqTable
          rowKey="id" loading={loading} dataSource={jobs} scroll={{ x: 986 }} tableLayout="fixed" size="middle"
          pagination={{ current: page, pageSize: DEFAULT_TABLE_PAGE_SIZE, total, hideOnSinglePage: true, showSizeChanger: false, onChange: setPage }}
          locale={{ emptyText: '暂无抽取记录' }}
          columns={[
            { title: '文档', render: (_, job) => {
              const names = (job.doc_ids?.length ? job.doc_ids : [job.doc_id]).map(id => docNames[id] || id);
              return <Tooltip title={names.map((name, i) => <div key={i}>{name}</div>)}>
                <div tabIndex={0}>
                  <span className="clamp-text">{names[0]}</span>
                  {names.length > 1 && <span className="table-subtext">等 {names.length} 份文档</span>}
                </div>
              </Tooltip>;
            } },
            { title: '抽取方式', width: 112, render: (_, job) => {
              const multiple = (job.doc_ids?.length ?? 0) > 1;
              if (job.focus_diseases?.length) return multiple ? '病种合并抽取' : '病种抽取';
              return multiple ? '批量抽取' : '文档独立抽取';
            } },
            { title: '抽取模板', width: 175, render: (_, job) => {
              const id = job.graph_template_id || job.knowledge_template_id;
              const label = (id && (templateNames[id] || id)) || (job.pack_id && (packNames[job.pack_id] || job.pack_id)) || '—';
              const focusList = job.focus_diseases || [];
              return (
                <div className="history-template">
                  <span>{label}</span>
                  {focusList.slice(0, 2).map(disease => (
                    <Tag key={disease} color="purple" bordered={false}>病种：{disease}</Tag>
                  ))}
                  {focusList.length > 2 && (
                    <Tooltip title={focusList.join('、')}>
                      <Tag color="purple" bordered={false}>+{focusList.length - 2} 病种</Tag>
                    </Tooltip>
                  )}
                  {job.template_status === 'deleted' ? (
                    <Tooltip title="该任务使用的模板已被删除">
                      <Tag color="default" bordered={false}>模板已删除</Tag>
                    </Tooltip>
                  ) : job.template_outdated ? (
                    <Tooltip title="该任务执行后模板结构已更新，建议按最新模板重新抽取">
                      <Tag color="orange" bordered={false}>模板已变更</Tag>
                    </Tooltip>
                  ) : null}
                </div>
              );
            } },
            { title: '开始时间', width: 114, dataIndex: 'created_at', render: (value: string) => new Date(value).toLocaleString() },
            { title: '状态', width: 94, render: (_, job) => (
              <Space size={4} wrap>
                <Tag color={jobStatuses[job.status]?.color}>{jobStatuses[job.status]?.label || job.status}</Tag>
                {['parsing', 'extracting'].includes(job.status) && `${job.progress ?? 0}%`}
              </Space>
            ) },
            { title: '任务信息', width: 132, render: (_, job) => (
              <Tooltip title={job.message}><span className={job.status === 'failed' ? 'clamp-text' : undefined} tabIndex={0}>{jobSummary(job.status, job.message)}</span></Tooltip>
            ) },
            { title: '操作', width: 104, fixed: 'right', render: (_, job) => job.status === 'success' ? (
              <Button type="link" size="small" onClick={() => viewResult(job)}>查看结果</Button>
            ) : '—' },
          ]}
        />
      </div>
      <Drawer title="抽取结果" width="min(1040px, 100vw)" open={Boolean(selectedJob)} onClose={() => setSelectedJob(undefined)}>
        {selectedJob && (
          <Space orientation="vertical" size={16} style={{ width: '100%' }}>
            <Select
              aria-label="抽取结果对应的文档" showSearch={SEARCHABLE_SELECT} style={{ width: '100%' }} value={resultDocId}
              options={(selectedJob.doc_ids?.length ? selectedJob.doc_ids : [selectedJob.doc_id]).map(id => ({
                value: id, label: docNames[id] || id,
              }))}
              onChange={setResultDocId}
            />
            {resultError ? <Alert showIcon type="error" title="无法加载抽取结果" description={resultError} /> : result ? (
              <>
                <Alert showIcon type={result.kind === 'snapshot' ? 'info' : 'warning'} title={result.kind === 'snapshot'
                  ? '以下是这次抽取结束时保存的结果。'
                  : '这条历史记录没有保存当时的结果。以下展示该文档的当前数据。'} />
                <Space wrap size={12}>
                  {resultDocId && <Link to={{
                    pathname: '/knowledge-data/graph',
                    search: new URLSearchParams({ doc_id: resultDocId }).toString(),
                  }}>前往知识图谱查看该文档数据</Link>}
                  {resultDocId && <DictionaryCandidateLink jobId={selectedJob.id} docId={resultDocId} />}
                  <Link to="/rules">前往规则中心审核与试算</Link>
                  {selectedJob.focus_diseases?.length ? (
                    <Space size={4} wrap>
                      <Typography.Text type="secondary">聚焦病种：</Typography.Text>
                      {selectedJob.focus_diseases.map(disease => (
                        <Tag key={disease} color="purple" bordered={false}>{disease}</Tag>
                      ))}
                    </Space>
                  ) : null}
                </Space>
                <ResultTabs key={resultDocId} data={result} nodeLabels={nodeLabels} />
              </>
            ) : <Spin />}
          </Space>
        )}
      </Drawer>
    </div>
  );
}
