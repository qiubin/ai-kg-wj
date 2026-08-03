import { GlobalOutlined, ImportOutlined, PlayCircleOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Form, Input, List, Modal, Space, Table, Tag, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useState } from 'react';
import { createCrawlerTask, getCrawlerResults, importCrawlerResults, listCrawlerTasks, runCrawlerTask } from '../api/crawler';
import type { CrawlerResult, CrawlerTask } from '../api/crawler';

const statusMap: Record<string, { color: string; label: string }> = {
  pending: { color: 'default', label: '待执行' },
  running: { color: 'processing', label: '执行中' },
  done: { color: 'success', label: '已完成' },
  failed: { color: 'error', label: '失败' },
};

export function Crawler() {
  const [tasks, setTasks] = useState<CrawlerTask[]>([]);
  const [loading, setLoading] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [resultsOpen, setResultsOpen] = useState(false);
  const [results, setResults] = useState<CrawlerResult[]>([]);
  const [resultsTitle, setResultsTitle] = useState('');
  const [currentTaskId, setCurrentTaskId] = useState('');
  const [form] = Form.useForm();

  async function refresh() {
    setLoading(true);
    try {
      setTasks(await listCrawlerTasks());
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { refresh(); }, []);

  async function handleCreate(values: { name: string; urls: string }) {
    const urls = values.urls.split(/[\n,]/).map(u => u.trim()).filter(Boolean);
    if (!urls.length) { message.warning('请输入至少一个 URL'); return; }
    await createCrawlerTask(values.name, urls);
    message.success('爬取任务已创建');
    setCreateOpen(false);
    form.resetFields();
    await refresh();
  }

  async function handleRun(taskId: string) {
    setLoading(true);
    try {
      await runCrawlerTask(taskId);
      message.success('爬取完成');
      await refresh();
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '爬取失败');
    } finally {
      setLoading(false);
    }
  }

  async function showResults(task: CrawlerTask) {
    const data = await getCrawlerResults(task.id);
    setResults(data);
    setResultsTitle(`爬取结果 - ${task.name}`);
    setCurrentTaskId(task.id);
    setResultsOpen(true);
  }

  async function handleImport() {
    const successIds = results.filter(r => r.status === 'success' && !r.doc_id).map(r => r.id);
    if (!successIds.length) {
      message.info('没有可导入的结果（已全部导入或无成功结果）');
      return;
    }
    try {
      const res = await importCrawlerResults(currentTaskId, successIds);
      message.success(`成功导入 ${res.imported} 篇为文档，可到「文档列表」进行知识抽取`);
      // Refresh results to show updated doc_id
      const data = await getCrawlerResults(currentTaskId);
      setResults(data);
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '导入失败');
    }
  }

  const columns: ColumnsType<CrawlerTask> = [
    { title: '任务名称', dataIndex: 'name', width: 200 },
    {
      title: '状态', dataIndex: 'status', width: 100,
      render: (s: string) => <Tag color={statusMap[s]?.color}>{statusMap[s]?.label || s}</Tag>
    },
    { title: 'URL 数', dataIndex: 'total_urls', width: 80 },
    { title: '已爬取', dataIndex: 'crawled_count', width: 80 },
    { title: '失败', dataIndex: 'failed_count', width: 80 },
    { title: '创建时间', dataIndex: 'created_at', width: 180 },
    {
      title: '操作', width: 200,
      render: (_, record) => (
        <Space>
          <Button size="small" icon={<PlayCircleOutlined />} onClick={() => handleRun(record.id)} loading={loading}>
            执行
          </Button>
          <Button size="small" onClick={() => showResults(record)}>结果</Button>
        </Space>
      )
    }
  ];

  return (
    <div style={{ background: '#fff', padding: 16, minHeight: 'calc(100vh - 120px)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
        <Typography.Title level={4} style={{ margin: 0 }}>
          <GlobalOutlined style={{ marginRight: 8 }} />网站爬取
        </Typography.Title>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={refresh}>刷新</Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>新建任务</Button>
        </Space>
      </div>

      <Table rowKey="id" columns={columns} dataSource={tasks} loading={loading} pagination={{ pageSize: 10 }} />

      <Modal title="新建爬取任务" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={() => form.submit()} okText="创建">
        <Form form={form} layout="vertical" onFinish={handleCreate}>
          <Form.Item name="name" label="任务名称" rules={[{ required: true, message: '请输入任务名称' }]}>
            <Input placeholder="例如：医学指南爬取" />
          </Form.Item>
          <Form.Item name="urls" label="目标 URL（每行一个或逗号分隔）" rules={[{ required: true, message: '请输入 URL' }]}>
            <Input.TextArea autoSize={{ minRows: 4, maxRows: 10 }} placeholder={'https://example.com/page1\nhttps://example.com/page2'} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal title={resultsTitle} open={resultsOpen} onCancel={() => setResultsOpen(false)} width={800}
        footer={
          <Space>
            <Button onClick={() => setResultsOpen(false)}>关闭</Button>
            <Button type="primary" icon={<ImportOutlined />} onClick={handleImport}>
              导入为文档
            </Button>
          </Space>
        }
      >
        <List
          dataSource={results}
          renderItem={item => (
            <List.Item>
              <div style={{ width: '100%' }}>
                <Space style={{ marginBottom: 4 }}>
                  <Tag color={item.status === 'success' ? 'green' : 'red'}>{item.status === 'success' ? '成功' : '失败'}</Tag>
                  {item.doc_id && <Tag color="blue">已导入</Tag>}
                  <Typography.Text strong>{item.title || item.url}</Typography.Text>
                </Space>
                <Typography.Paragraph type="secondary" style={{ margin: 0, fontSize: 12 }}>
                  {item.url}
                </Typography.Paragraph>
                {item.error && <Typography.Text type="danger" style={{ fontSize: 12 }}>{item.error}</Typography.Text>}
                {item.content_preview && (
                  <Typography.Paragraph style={{ margin: '4px 0 0', fontSize: 12, color: '#666' }} ellipsis={{ rows: 3 }}>
                    {item.content_preview}
                  </Typography.Paragraph>
                )}
              </div>
            </List.Item>
          )}
        />
      </Modal>
    </div>
  );
}
