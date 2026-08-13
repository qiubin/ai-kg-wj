import {
  DatabaseOutlined,
  DeleteOutlined,
  EditOutlined,
  FileTextOutlined,
  SaveOutlined,
  SearchOutlined,
  TagOutlined,
} from '@ant-design/icons';
import {
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Popconfirm,
  Row,
  Space,
  Spin,
  Statistic,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  deleteKnowledgeItem,
  getGeneratedKnowledge,
  listKnowledgeTemplates,
  KnowledgeTemplate,
} from '../../api/knowledge';
import { listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';

const formatTime = (v?: string) => (v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '—');

export function KnowledgeData() {
  const [items, setItems] = useState<any[]>([]);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<any>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [form] = Form.useForm();

  useEffect(() => {
    (async () => {
      setLoading(true);
      try {
        const [gen, docList, tpl] = await Promise.all([
          getGeneratedKnowledge(),
          listDocuments(),
          listKnowledgeTemplates('knowledge'),
        ]);
        setItems(gen.knowledge_items || []);
        setDocs(docList);
        setTemplates(tpl);
      } catch {
        message.error('加载知识数据失败');
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const docMap = useMemo(() => Object.fromEntries(docs.map(d => [d.id, d])), [docs]);
  const tplMap = useMemo(() => Object.fromEntries(templates.map(t => [t.id, t])), [templates]);

  const filtered = useMemo(() => {
    if (!search.trim()) return items;
    const q = search.toLowerCase();
    return items.filter(it => {
      const doc = docMap[it.doc_id];
      return (
        (it.title || '').toLowerCase().includes(q) ||
        (doc?.filename || '').toLowerCase().includes(q) ||
        (it.knowledge_type || '').toLowerCase().includes(q) ||
        (tplMap[it.template_id]?.name || '').toLowerCase().includes(q)
      );
    });
  }, [items, search, docMap, tplMap]);

  function openDetail(item: any) {
    setSelected(item);
    form.setFieldsValue((item.content || {}).content || {});
    setDrawerOpen(true);
  }

  function handleSave() {
    form.validateFields().then(() => {
      message.success('已保存（当前版本仅前端暂存，未写入后端）');
      setDrawerOpen(false);
    });
  }

  async function handleDeleteItem(item: any) {
    try {
      const result = await deleteKnowledgeItem(item.id);
      message.success(`已删除「${item.title}」（清理 ${result.deleted_sections} 个段落 / ${result.deleted_vectors} 条向量）`);
      setDrawerOpen(false);
      setItems(prev => prev.filter(x => x.id !== item.id));
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  }

  const columns = [
    {
      title: '知识条目',
      dataIndex: 'title',
      width: 260,
      ellipsis: true,
      render: (v: string, record: any) => (
        <Space direction="vertical" size={2} style={{ maxWidth: 240 }}>
          <Typography.Text strong ellipsis style={{ fontSize: 14 }}>{v || '—'}</Typography.Text>
          {record?.content?.item_key ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              实体：{record.content.item_key}
            </Typography.Text>
          ) : null}
        </Space>
      ),
    },
    {
      title: '源文档',
      dataIndex: 'doc_id',
      width: 220,
      ellipsis: true,
      render: (docId: string) => {
        const doc = docMap[docId];
        return doc ? (
          <Tooltip title={doc.filename}>
            <Space size={6}>
              <FileTextOutlined style={{ color: '#0E7490' }} />
              <Typography.Text style={{ fontSize: 13 }}>{doc.filename}</Typography.Text>
            </Space>
          </Tooltip>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{docId}</Typography.Text>
        );
      },
    },
    {
      title: '模板',
      dataIndex: 'template_id',
      width: 170,
      ellipsis: true,
      render: (tid: string) =>
        tplMap[tid] ? (
          <Tag color="cyan" bordered={false} style={{ borderRadius: 99, marginRight: 0 }}>
            {tplMap[tid].name}
          </Tag>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{tid || '—'}</Typography.Text>
        ),
    },
    {
      title: '抽取时间',
      dataIndex: 'created_at',
      width: 180,
      render: (v: string) => <span style={{ color: '#64748B', fontSize: 13 }}>{formatTime(v)}</span>,
    },
    {
      title: '操作',
      width: 150,
      fixed: 'right' as const,
      render: (_: any, record: any) => (
        <Space size={0}>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={(e) => { e.stopPropagation(); openDetail(record); }}>
            详情
          </Button>
          <Popconfirm
            title={`删除「${record.title}」?`}
            description="将同时清理该条目下的所有段落与向量索引"
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={(e) => { e?.stopPropagation?.(); handleDeleteItem(record); }}
            onCancel={(e) => e?.stopPropagation?.()}
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />} onClick={(e) => e.stopPropagation()}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const content = (selected?.content || {}) as any;
  const sections = (content.content || {}) as Record<string, string>;
  const catalog: any[] = content.catalog || [];
  const properties: Record<string, string> = content.properties || {};

  const tplPropertyLabels = useMemo(() => {
    const tpl = selected ? tplMap[selected.template_id] : undefined;
    const payload = (tpl?.payload || {}) as any;
    const candidates = [payload, payload[selected?.knowledge_type || '']];
    const propsArr: any[] = candidates
      .map(c => (c && Array.isArray(c.properties) ? c.properties : null))
      .find(arr => arr && arr.length > 0) || [];
    const m: Record<string, string> = {};
    propsArr.forEach((p: any) => { if (p && p.id) m[String(p.id)] = p.label || p.id; });
    return m;
  }, [selected, tplMap]);

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Page header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 16, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>结构化档案库</Typography.Title>
          <Typography.Text type="secondary">查看与管理从源文档中抽取出的结构化知识条目</Typography.Text>
        </div>
        <Input
          placeholder="搜索标题 / 文档 / 模板…"
          prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
          style={{ width: 300, borderRadius: 99 }}
          value={search}
          onChange={e => setSearch(e.target.value)}
          allowClear
        />
      </div>

      {/* Stats */}
      <Row gutter={16} style={{ marginBottom: 16 }}>
        <Col span={8}>
          <Card size="small" styles={{ body: { padding: '16px 20px' } }}>
            <Statistic
              title="知识条目"
              value={items.length}
              prefix={<DatabaseOutlined style={{ color: '#0E7490' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
        <Col span={8}>
          <Card size="small" styles={{ body: { padding: '16px 20px' } }}>
            <Statistic
              title="来源文档"
              value={docs.length}
              prefix={<FileTextOutlined style={{ color: '#6366F1' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
        <Col span={8}>
          <Card size="small" styles={{ body: { padding: '16px 20px' } }}>
            <Statistic
              title="知识模板"
              value={templates.length}
              prefix={<TagOutlined style={{ color: '#D97706' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
      </Row>

      {/* Table card */}
      <Card
        style={{ flex: 1, overflow: 'hidden', borderRadius: 12, border: '1px solid #E5E7EB' }}
        styles={{ body: { padding: 0, height: '100%', display: 'flex', flexDirection: 'column' } }}
      >
        <Spin spinning={loading}>
          {filtered.length === 0 && !loading ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={
                items.length === 0
                  ? '暂无抽取数据。请到「文档管理」上传文档，点击「知识+图谱抽取」生成知识条目'
                  : '没有匹配的搜索结果'
              }
              style={{ padding: '72px 0' }}
            />
          ) : (
            <Table
              rowKey="id"
              columns={columns}
              dataSource={filtered}
              className="borderless-table"
              pagination={{
                defaultPageSize: 10,
                showSizeChanger: true,
                showTotal: total => `共 ${total} 条`,
              }}
              size="middle"
              onRow={(record) => ({ onClick: () => openDetail(record), style: { cursor: 'pointer' } })}
              scroll={{ y: 'calc(100vh - 420px)' }}
            />
          )}
        </Spin>
      </Card>

      {/* Detail drawer */}
      <Drawer
        title={
          <Space size={8}>
            <DatabaseOutlined style={{ color: '#0E7490' }} />
            <Typography.Text strong style={{ fontSize: 16 }}>{selected?.title || '知识条目详情'}</Typography.Text>
            {selected?.content?.item_key ? <Tag color="cyan" bordered={false} style={{ borderRadius: 99 }}>实体条目</Tag> : null}
          </Space>
        }
        width={760}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        extra={
          <Button type="primary" icon={<SaveOutlined />} style={{ background: '#0E7490' }} onClick={handleSave}>
            保存修改
          </Button>
        }
      >
        {selected && (
          <div style={{ paddingBottom: 24 }}>
            {/* Meta card */}
            <div style={{ background: '#F8FAFC', padding: '16px 20px', borderRadius: 12, marginBottom: 20, border: '1px solid #E2E8F0' }}>
              <Descriptions column={2} size="small" colon={false}>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>}>
                  {docMap[selected.doc_id]?.filename || selected.doc_id}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>抽取时间</span>}>
                  {formatTime(selected.created_at)}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>模板</span>}>
                  {tplMap[selected.template_id]?.name || selected.template_id || '—'}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>条目 ID</span>}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>{selected.id}</Typography.Text>
                </Descriptions.Item>
              </Descriptions>
            </div>

            {/* Properties */}
            {Object.keys(properties).length > 0 && (
              <div style={{ marginBottom: 24 }}>
                <Typography.Title level={5} style={{ margin: '0 0 12px' }}>
                  模板属性 <Typography.Text type="secondary" style={{ fontSize: 13, fontWeight: 400 }}>（{Object.keys(properties).length} 项）</Typography.Text>
                </Typography.Title>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                  {Object.entries(properties).map(([pid, value]) => (
                    <div key={pid} style={{ background: '#F0F9FF', border: '1px solid #E0F2FE', borderRadius: 10, padding: '10px 14px' }}>
                      <div style={{ fontSize: 12, color: '#0284C7', marginBottom: 2, fontWeight: 500 }}>
                        {tplPropertyLabels[pid] || pid}
                      </div>
                      <div style={{ fontSize: 13, color: '#0F172A', lineHeight: 1.6 }}>{String(value)}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Catalog sections (editable) */}
            <div>
              <Typography.Title level={5} style={{ margin: '0 0 12px' }}>结构化内容</Typography.Title>
              <Form layout="vertical" form={form}>
                {catalog.length > 0
                  ? catalog.map((item: any, idx: number) => {
                      const sid = String(item.id || `section_${idx}`);
                      const label = item.label || sid;
                      return (
                        <Form.Item
                          key={sid}
                          name={sid}
                          label={
                            <Space size={8}>
                              <span style={{
                                display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                                width: 20, height: 20, borderRadius: 6, background: '#E6F4FF',
                                color: '#0E7490', fontSize: 12, fontWeight: 600,
                              }}>
                                {idx + 1}
                              </span>
                              <span style={{ fontWeight: 500 }}>{label}</span>
                            </Space>
                          }
                        >
                          <Input.TextArea
                            autoSize={{ minRows: 2, maxRows: 8 }}
                            style={{ borderRadius: 10, fontSize: 13, lineHeight: 1.7 }}
                          />
                        </Form.Item>
                      );
                    })
                  : Object.keys(sections).map(sid => (
                      <Form.Item key={sid} name={sid} label={<span style={{ fontWeight: 500 }}>{sid}</span>}>
                        <Input.TextArea autoSize={{ minRows: 2, maxRows: 8 }} style={{ borderRadius: 10, fontSize: 13, lineHeight: 1.7 }} />
                      </Form.Item>
                    ))}
              </Form>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  );
}
