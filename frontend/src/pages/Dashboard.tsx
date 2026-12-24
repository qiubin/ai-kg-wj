import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert, Button, Empty, Segmented, Skeleton, Tag, Tooltip } from 'antd';
import {
  ArrowRightOutlined, BranchesOutlined, CheckCircleOutlined, CloudUploadOutlined,
  FileTextOutlined, NodeIndexOutlined, ReloadOutlined, RightOutlined,
  ExclamationCircleOutlined, CloudSyncOutlined, AuditOutlined,
} from '@ant-design/icons';
import { getStats, type StatsData } from '../api/stats';
import { listKnowledgeTemplates, listKgNodesPage, listExtractionHistory, type KgNodesCounts, type ExtractJob } from '../api/knowledge';
import { buildGraphNodeLabelMap, graphNodeDisplayName } from './knowledge/graph/useGraphMeta';
import { parseStatus } from '../utils/documentQuality';
import { jobStatuses, jobSummary } from '../utils/extractionDisplay';

const graphUrl = '/knowledge-data/graph';
const format = (n?: number) => n == null ? '—' : n.toLocaleString('zh-CN');
const time = (value: string) => new Date(value).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
});

export function Dashboard() {
  const [stats, setStats] = useState<StatsData>();
  const [counts, setCounts] = useState<KgNodesCounts>();
  const [failed, setFailed] = useState<number>();
  const [jobs, setJobs] = useState<ExtractJob[]>();
  const [jobsLoading, setJobsLoading] = useState(true);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [recent, setRecent] = useState<'文档' | '抽取任务'>('文档');

  useEffect(() => {
    const request = new AbortController();
    const { signal } = request;
    setLoading(true);
    getStats().then(data => { if (!signal.aborted) setStats(data); })
      .catch(() => { if (!signal.aborted) setStats(undefined); })
      .finally(() => { if (!signal.aborted) setLoading(false); });
    listKnowledgeTemplates('graph').then(items => {
      if (!signal.aborted) setLabels(buildGraphNodeLabelMap(items));
    }).catch(() => {});
    listKgNodesPage({ page_size: 1, include_summary: true }, signal)
      .then(result => { if (!signal.aborted) setCounts(result.counts); })
      .catch(() => { if (!signal.aborted) setCounts(undefined); });
    listExtractionHistory({ page: 1, page_size: 1, status: 'failed' }, signal)
      .then(result => { if (!signal.aborted) setFailed(result.total); })
      .catch(() => { if (!signal.aborted) setFailed(undefined); });
    setJobsLoading(true);
    listExtractionHistory({ page: 1, page_size: 7 }, signal)
      .then(result => { if (!signal.aborted) setJobs(result.items); })
      .catch(() => { if (!signal.aborted) setJobs(undefined); })
      .finally(() => { if (!signal.aborted) setJobsLoading(false); });
    return () => request.abort();
  }, [revision]);

  const refresh = () => setRevision(n => n + 1);
  if (loading && !stats) return <Skeleton active paragraph={{ rows: 10 }} />;
  if (!stats) return <Alert type="error" showIcon title="无法加载工作台数据" action={<Button onClick={refresh}>重试</Button>} />;

  const { documents, graph, recent_documents: docs, node_label_distribution: dist } = stats;
  const metrics = [
    { title: '源文档', value: documents.total, detail: `已解析 ${format(documents.indexed)} 份`, icon: <FileTextOutlined />, path: '/documents' },
    { title: '有效实体', value: graph.nodes_active, detail: `在库节点 ${format(counts?.all)} 个`, icon: <NodeIndexOutlined />, path: graphUrl },
    { title: '有效关系', value: graph.relationships_active, detail: `在库关系 ${format(counts?.relationships)} 条`, icon: <BranchesOutlined />, path: graphUrl },
    { title: '已同步节点', value: counts?.synced, detail: `待同步 ${format(counts?.unsynced)} 个`, icon: <CheckCircleOutlined />, path: graphUrl + '?status=synced' },
  ];
  const tasks = [
    { title: '待处理节点', value: counts?.pending, path: graphUrl + '?status=pending', icon: <AuditOutlined /> },
    { title: '抽取失败', value: failed, path: '/extraction-history?status=failed', icon: <ExclamationCircleOutlined /> },
    { title: '待同步节点', value: counts?.unsynced, path: graphUrl + '?status=unsynced', icon: <CloudSyncOutlined /> },
  ];
  const showDocs = recent === '文档';
  const rows = showDocs ? docs.map(doc => ({
    id: doc.id, title: doc.title || doc.filename, date: doc.created_at, status: parseStatus(doc.status),
    detail: doc.filename, path: '/documents',
  })) : jobs?.map(job => {
    const name = docs.find(doc => doc.id === job.doc_id)?.filename;
    return {
      id: job.id, date: job.created_at, path: '/extraction-history',
      title: job.focus_diseases?.join('、') || name || '知识抽取',
      detail: jobSummary(job.status, job.message),
      status: { text: jobStatuses[job.status]?.label || '处理中', color: jobStatuses[job.status]?.color },
    };
  });

  return (
    <div className="dashboard">
      <header className="dashboard-heading">
        <h1>知识生产工作台</h1>
        <Button aria-label="刷新工作台" title="刷新工作台" loading={loading} icon={<ReloadOutlined />} onClick={refresh} />
        <Link className="dashboard-action" to="/documents"><CloudUploadOutlined /> 文档管理</Link>
      </header>
      <div className="dashboard-metrics">
        {metrics.map(m => (
          <Link className="dashboard-card metric" to={m.path} key={m.title}>
            <span className="metric-icon">{m.icon}</span>
            <span>{m.title}</span>
            <strong>{format(m.value)}</strong>
            <small>{m.detail}</small>
          </Link>
        ))}
      </div>

      <section className="dashboard-card task-bar">
        <h2>生产待办</h2>
        {tasks.map(t => (
          <Link key={t.title} to={t.path}>
            {t.icon} {t.title} <strong>{format(t.value)}</strong><RightOutlined />
          </Link>
        ))}
      </section>

      <div className="dashboard-panels">
        <section className="dashboard-card">
          <header><h2>有效实体分布</h2><small>按数量排名 · 前 8 类</small></header>
          {dist.length === 0 ? <Empty description="暂无有效实体" /> : (
            <div className="entity-ranks">
              {dist.map(d => {
                const label = graphNodeDisplayName(d.label, labels) || '未分类';
                return (
                  <div key={d.label} title={label}>
                    <span>{label}</span>
                    <div><i style={{ width: `${100 * d.cnt / Math.max(1, dist[0].cnt)}%` }} /></div>
                    <b>{format(d.cnt)}</b>
                  </div>
                );
              })}
            </div>
          )}
        </section>
        <section className="dashboard-card">
          <header>
            <h2>最近记录</h2>
            <Segmented options={['文档', '抽取任务']} value={recent} onChange={setRecent} />
            <Link to={showDocs ? '/documents' : '/extraction-history'}>查看全部 <ArrowRightOutlined /></Link>
          </header>
          {!showDocs && jobsLoading ? <Skeleton active /> : !rows ? <Empty description="抽取记录暂不可用" /> : rows.length === 0
            ? <Empty description={`暂无${recent}`} />
            : rows.map(row => (
              <Link className="recent-row" key={row.id} to={row.path}>
                <FileTextOutlined />
                <div>
                  <Tooltip title={row.detail}><strong>{row.title}</strong></Tooltip>
                  <small>{time(row.date)}{!showDocs && ' · ' + row.detail}</small>
                </div>
                <Tag bordered={false} color={row.status.color}>{row.status.text}</Tag>
              </Link>
            ))}
        </section>
      </div>
    </div>
  );
}
