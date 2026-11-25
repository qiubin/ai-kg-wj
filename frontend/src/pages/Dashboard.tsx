import { Card, Col, Row, Statistic, Typography, Timeline, Tag, Space, Spin, Empty } from 'antd';
import { 
  FileTextOutlined, 
  NodeIndexOutlined, 
  CheckCircleOutlined,
  ClockCircleOutlined,
  SyncOutlined,
  BranchesOutlined
} from '@ant-design/icons';
import { useEffect, useRef, useState } from 'react';
import * as echarts from 'echarts';
import { getStats, StatsData } from '../api/stats';
import { listKnowledgeTemplates } from '../api/knowledge';
import { buildGraphNodeLabelMap, graphNodeDisplayName } from './knowledge/graph/useGraphMeta';

const statusColorMap: Record<string, string> = {
  uploaded: 'blue', parsing: 'processing', parsed: 'cyan',
  indexing: 'processing', indexed: 'green', failed: 'red',
};

// Backend stores UTC timestamps ("2026-08-11T02:07:19Z"); render in local time.
function formatTime(value?: string) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function Dashboard() {
  const pieChartRef = useRef<HTMLDivElement>(null);
  const [stats, setStats] = useState<StatsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [pieChart, setPieChart] = useState<echarts.ECharts | null>(null);
  const [nodeLabels, setNodeLabels] = useState<Record<string, string>>({});

  useEffect(() => {
    getStats().then(setStats).catch(() => {}).finally(() => setLoading(false));
    void listKnowledgeTemplates('graph').then(items => setNodeLabels(buildGraphNodeLabelMap(items))).catch(() => {});
  }, []);

  useEffect(() => {
    if (!stats || !pieChartRef.current) return;
    const chart = pieChart ? pieChart : echarts.init(pieChartRef.current);
    if (!pieChart) setPieChart(chart);

    const dist = stats.node_label_distribution || [];
    const displayLabel = (code: string) => graphNodeDisplayName(code, nodeLabels);
    const colors = ['#0E7490', '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899', '#14b8a6'];
    const options: echarts.EChartsOption = {
      tooltip: {
        trigger: 'item',
        renderMode: 'richText',
        formatter: params => {
          const item = Array.isArray(params) ? params[0] : params;
          if (!item || !dist.length) return '暂无数据';
          return `${displayLabel(item.name)} · ${item.value} 个`;
        },
      },
      legend: { top: 'bottom', formatter: displayLabel, textStyle: { color: '#6b7280' } },
      series: [{
        name: '实体分布',
        type: 'pie',
        radius: ['40%', '70%'],
        avoidLabelOverlap: false,
        itemStyle: { borderRadius: 10, borderColor: '#fff', borderWidth: 2 },
        label: { show: false, position: 'center' },
        emphasis: { label: { show: true, formatter: ({ name }) => displayLabel(name), fontSize: 18, fontWeight: 'bold', color: '#1f2937' } },
        labelLine: { show: false },
        data: dist.length > 0
          ? dist.map((d, i) => ({ value: d.cnt, name: d.label || '未分类', itemStyle: { color: colors[i % colors.length] } }))
          : [{ value: 1, name: '暂无数据', itemStyle: { color: '#e5e7eb' } }],
      }],
    };
    chart.setOption(options);

    const handleResize = () => chart.resize();
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, [stats, nodeLabels]);

  if (loading) {
    return <div style={{ textAlign: 'center', padding: 100 }}><Spin size="large" /></div>;
  }

  if (!stats) {
    return <Empty description="无法加载统计数据，请确认后端服务已启动" />;
  }

  const { documents, graph, templates } = stats;
  const totalNodes = graph.nodes_active;

  return (
    <div style={{ maxWidth: 1400, margin: '0 auto' }}>
      <div style={{ marginBottom: 24 }}>
        <Typography.Title level={3} style={{ margin: 0, color: '#1f2937' }}>工作台概览</Typography.Title>
        <Typography.Text type="secondary">
          专科知识生产平台 — 共 {documents.total} 份文档，{totalNodes} 个图谱实体
        </Typography.Text>
      </div>

      <Row gutter={[16, 16]}>
        <Col span={8}>
          <Card bordered={false} style={{ height: '100%' }}>
            <Statistic 
              title={<span style={{ color: '#6b7280' }}>源文档 (份)</span>} 
              value={documents.total} 
              prefix={<FileTextOutlined style={{ color: '#0E7490', marginRight: 8 }} />} 
              valueStyle={{ color: '#1f2937', fontWeight: 600 }}
            />
            <div style={{ marginTop: 12, fontSize: 12, color: '#6b7280' }}>
              已解析 {documents.indexed} 份
            </div>
          </Card>
        </Col>
        <Col span={8}>
          <Card bordered={false} style={{ height: '100%' }}>
            <Statistic 
              title={<span style={{ color: '#6b7280' }}>图谱实体 (个)</span>} 
              value={totalNodes}
              prefix={<NodeIndexOutlined style={{ color: '#3b82f6', marginRight: 8 }} />} 
              valueStyle={{ color: '#1f2937', fontWeight: 600 }}
            />
            <div style={{ marginTop: 12, fontSize: 12, color: '#6b7280' }}>
              已入图 {graph.nodes_active}
            </div>
          </Card>
        </Col>
        <Col span={8}>
          <Card bordered={false} style={{ height: '100%' }}>
            <Statistic 
              title={<span style={{ color: '#6b7280' }}>图谱关系 (条)</span>} 
              value={graph.relationships_active}
              prefix={<BranchesOutlined style={{ color: '#10b981', marginRight: 8 }} />} 
              valueStyle={{ color: '#1f2937', fontWeight: 600 }}
            />
            <div style={{ marginTop: 12, fontSize: 12, color: '#6b7280' }}>
              模板 {templates.total} 个
            </div>
          </Card>
        </Col>

        {/* Pie Chart */}
        <Col span={10}>
          <Card bordered={false} title={<span style={{ fontWeight: 600 }}>实体类型分布</span>}>
            <div ref={pieChartRef} style={{ width: '100%', height: 320 }}></div>
          </Card>
        </Col>

        {/* Recent Documents */}
        <Col span={14}>
          <Card bordered={false} title={<span style={{ fontWeight: 600 }}>最近文档</span>} style={{ height: '100%' }}>
            {stats.recent_documents.length === 0 ? (
              <Empty description="暂无文档" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <Timeline
                items={stats.recent_documents.map(doc => ({
                  color: doc.status === 'indexed' ? 'green' : doc.status === 'failed' ? 'red' : 'blue',
                  children: (
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <div>
                        <Typography.Text strong>{doc.title || doc.filename}</Typography.Text>
                        <div style={{ fontSize: 12, color: '#999' }}>{formatTime(doc.created_at)}</div>
                      </div>
                      <Tag color={statusColorMap[doc.status] || 'default'}>{doc.status}</Tag>
                    </div>
                  ),
                }))}
              />
            )}
          </Card>
        </Col>

        {/* Recent Jobs */}
        <Col span={24}>
          <Card bordered={false} title={<span style={{ fontWeight: 600 }}>最近抽取任务</span>}>
            {stats.recent_jobs.length === 0 ? (
              <Empty description="暂无抽取记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />
            ) : (
              <Space direction="vertical" style={{ width: '100%' }} size="small">
                {stats.recent_jobs.map(job => (
                  <div key={job.id} style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '4px 0' }}>
                    <Tag color={job.status === 'success' ? 'green' : job.status === 'running' ? 'processing' : 'red'}>
                      {job.status === 'success' ? '成功' : job.status === 'running' ? '执行中' : '失败'}
                    </Tag>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{job.doc_id}</Typography.Text>
                    <Typography.Text style={{ fontSize: 12 }}>{job.message || '-'}</Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 'auto' }}>
                      {formatTime(job.created_at)}
                    </Typography.Text>
                  </div>
                ))}
              </Space>
            )}
          </Card>
        </Col>
      </Row>
    </div>
  );
}
