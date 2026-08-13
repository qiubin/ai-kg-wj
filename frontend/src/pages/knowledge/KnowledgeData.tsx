import { SearchOutlined, EditOutlined, DeleteOutlined, SaveOutlined, DatabaseOutlined, FileTextOutlined, SyncOutlined } from '@ant-design/icons';
import { Button, Input, Table, message, Typography, Space, Drawer, Tag, Form, Descriptions, Empty, Spin, Popconfirm } from 'antd';
import { useEffect, useState, useMemo } from 'react';
import { deleteKnowledgeItem, getGeneratedKnowledge, listKnowledgeTemplates, KnowledgeTemplate } from '../../api/knowledge';
import { listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';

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
      } catch (e) {
        message.error('加载知识数据失败');
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const docMap = useMemo(() => {
    const m: Record<string, DocumentItem> = {};
    docs.forEach(d => { m[d.id] = d; });
    return m;
  }, [docs]);

  const tplMap = useMemo(() => {
    const m: Record<string, KnowledgeTemplate> = {};
    templates.forEach(t => { m[t.id] = t; });
    return m;
  }, [templates]);

  const filtered = useMemo(() => {
    if (!search.trim()) return items;
    const q = search.toLowerCase();
    return items.filter(it => {
      const doc = docMap[it.doc_id];
      return (
        (it.title || '').toLowerCase().includes(q) ||
        (doc?.filename || '').toLowerCase().includes(q) ||
        (it.knowledge_type || '').toLowerCase().includes(q)
      );
    });
  }, [items, search, docMap]);

  function openDetail(item: any) {
    setSelected(item);
    const content = item.content || {};
    const sections = content.content || {};
    // Pre-fill form with summary first, then other sections
    form.setFieldsValue(sections);
    setDrawerOpen(true);
  }

  function handleSave() {
    form.validateFields().then(() => {
      message.success('已保存（仅前端展示，未写入后端）');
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
      title: '标题', dataIndex: 'title', width: 240, ellipsis: true,
      render: (v: string) => <Typography.Text strong>{v || '—'}</Typography.Text>,
    },
    {
      title: '源文档', dataIndex: 'doc_id', width: 220, ellipsis: true,
      render: (docId: string) => {
        const doc = docMap[docId];
        return doc ? (
          <Space size={4}>
            <FileTextOutlined style={{ color: '#EF4444' }} />
            <Typography.Text style={{ fontSize: 13 }}>{doc.filename}</Typography.Text>
          </Space>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{docId}</Typography.Text>
        );
      },
    },
    {
      title: '模板', dataIndex: 'template_id', width: 180, ellipsis: true,
      render: (tid: string) => tplMap[tid]
        ? <Tag color="blue" bordered={false}>{tplMap[tid].name}</Tag>
        : <Typography.Text type="secondary" style={{ fontSize: 12 }}>{tid || '—'}</Typography.Text>,
    },
    {
      title: '抽取时间', dataIndex: 'created_at', width: 180,
      render: (v: string) => v ? new Date(v).toLocaleString('zh-CN') : '—',
    },
    {
      title: '操作', width: 240, fixed: 'right' as const,
      render: (_: any, record: any) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<SyncOutlined />} onClick={(e) => { e.stopPropagation(); }}>同步</Button>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={(e) => { e.stopPropagation(); openDetail(record); }}>
            查看详情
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

  const sections = (selected?.content?.content || {}) as Record<string, string>;
  const catalog: any[] = selected?.content?.catalog || [];
  const properties: Record<string, string> = (selected?.content?.properties || {}) as Record<string, string>;

  const tplPropertyLabels = useMemo(() => {
    const tpl = selected ? tplMap[selected.template_id] : undefined;
    const payload = (tpl?.payload || {}) as any;
    // Template payload may be {comment, properties, catalog, content} at top
    // level, or keyed by knowledge_type. Look in both.
    const candidates = [payload, payload[selected?.knowledge_type || '']];
    const propsArr: any[] = candidates
      .map(c => (c && Array.isArray(c.properties) ? c.properties : null))
      .find(arr => arr && arr.length > 0) || [];
    const m: Record<string, string> = {};
    propsArr.forEach((p: any) => { if (p && p.id) m[String(p.id)] = p.label || p.id; });
    return m;
  }, [selected, tplMap]);

  return (
    <div style={{ padding: 16, background: '#F3F4F6', minHeight: 'calc(100vh - 64px)' }}>
      <div style={{ background: '#fff', borderRadius: 12, padding: '20px 24px', border: '1px solid #E5E7EB' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
          <Space>
            <DatabaseOutlined style={{ color: '#0E7490', fontSize: 18 }} />
            <Typography.Title level={5} style={{ margin: 0 }}>结构化档案库</Typography.Title>
            <Tag color="cyan" bordered={false}>{items.length} 条</Tag>
          </Space>
          <Input
            placeholder="搜索标题/文档/模板..."
            prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
            style={{ width: 280, borderRadius: 20 }}
            value={search}
            onChange={e => setSearch(e.target.value)}
            allowClear
          />
        </div>

        <Spin spinning={loading}>
          {filtered.length === 0 && !loading ? (
            <Empty
              description={items.length === 0 ? '暂无抽取数据。请到「源文档管理」上传文档，点击「✨ 知识+图谱抽取」生成知识条目' : '没有匹配的结果'}
              style={{ padding: '60px 0' }}
            />
          ) : (
            <Table
              rowKey="id"
              columns={columns}
              dataSource={filtered}
              pagination={{ defaultPageSize: 10, showSizeChanger: true, showTotal: total => `共 ${total} 条` }}
              size="middle"
              onRow={(record) => ({ onClick: () => openDetail(record), style: { cursor: 'pointer' } })}
            />
          )}
        </Spin>
      </div>

      <Drawer
        title={
          <Space>
            <DatabaseOutlined />
            <Typography.Text strong>{selected?.title || '知识条目详情'}</Typography.Text>
          </Space>
        }
        width={760}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        extra={<Button type="primary" icon={<SaveOutlined />} onClick={handleSave}>保存</Button>}
      >
        {selected && (
          <div>
            <div style={{ background: '#F8FAFC', padding: 16, borderRadius: 8, marginBottom: 20, border: '1px solid #E2E8F0' }}>
              <Descriptions column={2} size="small">
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>}>
                  {docMap[selected.doc_id]?.filename || selected.doc_id}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>抽取时间</span>}>
                  {selected.created_at ? new Date(selected.created_at).toLocaleString('zh-CN') : '—'}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>模板</span>}>
                  {tplMap[selected.template_id]?.name || selected.template_id || '—'}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>知识ID</span>}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>{selected.id}</Typography.Text>
                </Descriptions.Item>
              </Descriptions>
            </div>

            <Typography.Title level={5} style={{ marginTop: 0 }}>结构化字段（可编辑）</Typography.Title>

            {Object.keys(properties).length > 0 && (
              <div style={{ background: '#F0F9FF', border: '1px solid #BAE6FD', borderRadius: 8, padding: 16, marginBottom: 20 }}>
                <Typography.Text strong style={{ color: '#0369A1', display: 'block', marginBottom: 12 }}>
                  📋 模板属性（{Object.keys(properties).length} 项）
                </Typography.Text>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px 20px' }}>
                  {Object.entries(properties).map(([pid, value]) => (
                    <div key={pid}>
                      <div style={{ fontSize: 11, color: '#64748B', marginBottom: 2 }}>{tplPropertyLabels[pid] || pid}</div>
                      <div style={{ fontSize: 13, color: '#0F172A' }}>{value}</div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <Form layout="vertical" form={form}>
              {catalog.length > 0 ? (
                catalog.map((item: any, idx: number) => {
                  const sid = String(item.id || `section_${idx}`);
                  const label = item.label || sid;
                  return (
                    <Form.Item key={sid} name={sid} label={<span style={{ fontWeight: 500 }}>{label}</span>}>
                      <Input.TextArea autoSize={{ minRows: 2, maxRows: 8 }} />
                    </Form.Item>
                  );
                })
              ) : (
                Object.keys(sections).map(sid => (
                  <Form.Item key={sid} name={sid} label={<span style={{ fontWeight: 500 }}>{sid}</span>}>
                    <Input.TextArea autoSize={{ minRows: 2, maxRows: 8 }} />
                  </Form.Item>
                ))
              )}
            </Form>
          </div>
        )}
      </Drawer>
    </div>
  );
}
