import {
  CloudUploadOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  EditOutlined,
  ExclamationCircleOutlined,
  FileTextOutlined,
  ReloadOutlined,
  SaveOutlined,
  SearchOutlined,
  TagOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Row,
  Select,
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
  syncKnowledgeToBusiness,
  updateKnowledgeItem,
  approveKnowledgeItems,
  rejectKnowledgeItems,
  KnowledgeSyncResult,
  KnowledgeTemplate,
} from '../../api/knowledge';
import { listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';

const formatTime = (v?: string) => (v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '—');

// 质量标记 -> 可读文案（L1 自动门禁产出的可疑原因）
const QUALITY_FLAG_LABELS: Record<string, string> = {
  low_fill: '字段填充率过低',
  doc_level_fallback: '疑似文档级兜底（标题=文档名，未按实体拆分）',
  select_out_of_dict: '枚举字段取值不在字典内',
  props_empty: '模板声明的属性全部为空',
  label_not_in_template: '实体类型不在图谱模板声明内',
};

export function KnowledgeData() {
  const [items, setItems] = useState<any[]>([]);
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [loading, setLoading] = useState(false);

  // Search & Filter state
  const [inputFilters, setInputFilters] = useState({
    keyword: '',
    itemKey: '',
    docId: undefined as string | undefined,
    templateId: undefined as string | undefined,
  });
  const [queryFilters, setQueryFilters] = useState({
    keyword: '',
    itemKey: '',
    docId: undefined as string | undefined,
    templateId: undefined as string | undefined,
  });

  // Table selection
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);

  // Drawer state
  const [selected, setSelected] = useState<any>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [savingItem, setSavingItem] = useState(false);
  const [form] = Form.useForm();
  const [propForm] = Form.useForm();

  // Sync state
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<KnowledgeSyncResult | null>(null);
  const [syncStats, setSyncStats] = useState<{ synced_knowledge_count?: number }>({});

  async function fetchData() {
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
      setSyncStats(gen.sync_stats || {});
    } catch {
      message.error('加载知识数据失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchData();
  }, []);

  const docMap = useMemo(() => Object.fromEntries(docs.map(d => [d.id, d])), [docs]);
  const tplMap = useMemo(() => Object.fromEntries(templates.map(t => [t.id, t])), [templates]);

  const syncedCount = useMemo(() => {
    return items.filter(it => it.is_synced).length;
  }, [items]);

  const filtered = useMemo(() => {
    return items.filter(it => {
      if (queryFilters.docId && it.doc_id !== queryFilters.docId) return false;
      if (queryFilters.templateId && it.template_id !== queryFilters.templateId) return false;
      if (queryFilters.itemKey) {
        const ik = (it.content?.item_key || '').toLowerCase();
        if (!ik.includes(queryFilters.itemKey.toLowerCase())) return false;
      }
      if (queryFilters.keyword) {
        const q = queryFilters.keyword.toLowerCase();
        const doc = docMap[it.doc_id];
        const matchTitle = (it.title || '').toLowerCase().includes(q);
        const matchDoc = (doc?.filename || '').toLowerCase().includes(q);
        const matchType = (it.knowledge_type || '').toLowerCase().includes(q);
        const matchTpl = (tplMap[it.template_id]?.name || '').toLowerCase().includes(q);
        if (!matchTitle && !matchDoc && !matchType && !matchTpl) return false;
      }
      return true;
    });
  }, [items, queryFilters, docMap, tplMap]);

  function handleQuery() {
    setQueryFilters({ ...inputFilters });
  }

  function handleReset() {
    const def = { keyword: '', itemKey: '', docId: undefined, templateId: undefined };
    setInputFilters(def);
    setQueryFilters(def);
  }

  function openDetail(item: any) {
    setSelected(item);
    const content = item.content || {};
    form.setFieldsValue({
      title: item.title || '',
      ...(content.content || {}),
    });
    propForm.setFieldsValue(content.properties || {});
    setDrawerOpen(true);
  }

  async function handleSave() {
    if (!selected) return;
    try {
      setSavingItem(true);
      const values = await form.validateFields();
      const propValues = propForm.getFieldsValue();
      const { title, ...sections } = values;

      const updatedContent = {
        ...(selected.content || {}),
        content: sections,
        properties: propValues,
      };

      await updateKnowledgeItem(selected.id, {
        title: title || selected.title,
        content: updatedContent,
      });

      message.success('知识条目保存成功');
      setDrawerOpen(false);

      // Update state locally
      setItems(prev => prev.map(it => (it.id === selected.id ? { ...it, title: title || it.title, content: updatedContent } : it)));
    } catch (err: any) {
      message.error(`保存失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setSavingItem(false);
    }
  }

  async function handleDeleteItem(item: any) {
    try {
      const result = await deleteKnowledgeItem(item.id);
      message.success(`已删除「${item.title}」（清理 ${result.deleted_sections} 个段落 / ${result.deleted_vectors} 条向量）`);
      setDrawerOpen(false);
      setItems(prev => prev.filter(x => x.id !== item.id));
      setSelectedRowKeys(prev => prev.filter(k => k !== item.id));
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  }

  // 审核：通过/拒绝待审核知识条目
  async function handleReview(item: any, action: 'approve' | 'reject') {
    try {
      if (action === 'approve') {
        const res = await approveKnowledgeItems(item.doc_id, [item.id]);
        message.success(`已通过「${item.title}」（${res.approved_items} 条）`);
        setItems(prev => prev.map(it => (it.id === item.id ? { ...it, status: 'active' } : it)));
      } else {
        const res = await rejectKnowledgeItems(item.doc_id, [item.id]);
        message.success(`已拒绝并删除「${item.title}」（含 ${res.deleted_sections} 个段落）`);
        setItems(prev => prev.filter(x => x.id !== item.id));
        setSelectedRowKeys(prev => prev.filter(k => k !== item.id));
        setDrawerOpen(false);
      }
    } catch (err: any) {
      message.error(`审核失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  }

  // Sync core method
  async function executeSync(itemIds?: string[]) {
    setSyncing(true);
    try {
      message.loading({ content: '正在同步知识数据到业务库…', key: 'biz_sync', duration: 0 });
      const res = await syncKnowledgeToBusiness(itemIds ? { item_ids: itemIds } : {});
      setSyncResult(res);
      message.destroy('biz_sync');
      message.success(`同步完成：新增 ${res.inserted} / 更新 ${res.updated} / 跳过 ${res.skipped}`);
      setSelectedRowKeys([]);
      await fetchData();
    } catch (err: any) {
      message.destroy('biz_sync');
      message.error(`同步失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setSyncing(false);
    }
  }

  // Sync handler for the toolbar "同步" button: "选几条同步几条就行，执行的时候提醒是否有全量同步"
  function handleToolbarSync() {
    if (selectedRowKeys.length > 0) {
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【批量同步】确认同步勾选条目？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <p>您已勾选 <b>{selectedRowKeys.length}</b> 条结构化知识条目。</p>
            <p style={{ color: '#64748B', fontSize: 13 }}>将写入业务库 <code>zycdss.k_knowledge</code>（按 名称+类型 幂等去重，已有则更新）。</p>
          </div>
        ),
        okText: `确认同步 (${selectedRowKeys.length} 条)`,
        cancelText: '取消',
        okButtonProps: { style: { background: '#0E7490' } },
        onOk: () => executeSync(selectedRowKeys as string[]),
      });
    } else if (filtered.length < items.length && filtered.length > 0) {
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【条件筛选同步】确认同步当前筛选条目？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <p>当前未勾选特定条目，将同步当前筛选匹配的 <b>{filtered.length}</b> 条知识条目。</p>
            <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.k_knowledge</code></p>
          </div>
        ),
        okText: `确认同步筛选 (${filtered.length} 条)`,
        cancelText: '取消',
        okButtonProps: { style: { background: '#0E7490' } },
        onOk: () => executeSync(filtered.map(x => x.id)),
      });
    } else {
      if (items.length === 0) {
        message.warning('当前无任何知识数据');
        return;
      }
      Modal.confirm({
        title: <Space><CloudUploadOutlined style={{ color: '#D97706' }} /><span>【全量同步提醒】确定全量同步所有知识条目？</span></Space>,
        icon: <ExclamationCircleOutlined style={{ color: '#D97706' }} />,
        content: (
          <div style={{ marginTop: 8 }}>
            <Alert
              type="warning"
              showIcon
              message="注意：您正在触发全量同步"
              description={`本次将全量同步全部 ${items.length} 条结构化知识到业务库。系统将遍历库中所有条目进行幂等写入与更新。`}
              style={{ marginBottom: 12 }}
            />
            <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.k_knowledge</code></p>
          </div>
        ),
        okText: `确认执行全量同步 (${items.length} 条)`,
        cancelText: '取消',
        okButtonProps: { danger: true },
        onOk: () => executeSync(),
      });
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
      title: '审核状态',
      width: 130,
      render: (_: any, r: any) => {
        const flags: string[] = Array.isArray(r.quality_flags)
          ? r.quality_flags
          : (() => { try { return JSON.parse(r.quality_flags || '[]'); } catch { return []; } })();
        const flagText = flags.map(f => QUALITY_FLAG_LABELS[f] || f).join('；');
        const score = typeof r.quality_score === 'number' ? Math.round(r.quality_score * 100) : null;
        if (r.status === 'pending') {
          return (
            <Tooltip title={flagText ? `质量分 ${score ?? '—'}% · ${flagText}` : `质量分 ${score ?? '—'}%`}>
              <Tag color="orange" bordered={false} style={{ borderRadius: 99 }}>
                待审核{score !== null ? ` ${score}%` : ''}
              </Tag>
            </Tooltip>
          );
        }
        return (
          <Tooltip title={flagText || undefined}>
            <Tag color="green" bordered={false} style={{ borderRadius: 99 }}>已通过</Tag>
          </Tooltip>
        );
      },
    },
    {
      title: '同步状态',
      width: 105,
      render: (_: any, r: any) =>
        r.is_synced ? (
          <Tag color="blue" bordered={false} style={{ borderRadius: 99 }}>已同步</Tag>
        ) : (
          <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未同步</Tag>
        ),
    },
    {
      title: '抽取时间',
      dataIndex: 'created_at',
      width: 160,
      render: (v: string) => <span style={{ color: '#64748B', fontSize: 13 }}>{formatTime(v)}</span>,
    },
    {
      title: '操作',
      width: 200,
      fixed: 'right' as const,
      render: (_: any, record: any) => (
        <Space size={2}>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={(e) => { e.stopPropagation(); openDetail(record); }}>
            详情
          </Button>
          {record.status === 'pending' && (
            <>
              <Button type="link" size="small" style={{ color: '#16A34A' }} onClick={(e) => { e.stopPropagation(); handleReview(record, 'approve'); }}>
                通过
              </Button>
              <Popconfirm
                title={`拒绝并删除「${record.title}」？`}
                description="拒绝后该条目及其段落将被移除，不可恢复"
                okText="拒绝"
                okType="danger"
                cancelText="取消"
                onConfirm={(e) => { e?.stopPropagation?.(); handleReview(record, 'reject'); }}
                onCancel={(e) => e?.stopPropagation?.()}
              >
                <Button type="link" size="small" danger onClick={(e) => e.stopPropagation()}>
                  拒绝
                </Button>
              </Popconfirm>
            </>
          )}
          <Popconfirm
            title={`同步「${record.title}」到业务库？`}
            description="将单条写入 zycdss.k_knowledge（幂等更新）"
            okText="同步"
            cancelText="取消"
            onConfirm={(e) => { e?.stopPropagation?.(); executeSync([record.id]); }}
            onCancel={(e) => e?.stopPropagation?.()}
          >
            <Button type="link" size="small" icon={<CloudUploadOutlined />} style={{ color: '#0E7490' }} onClick={(e) => e.stopPropagation()}>
              同步
            </Button>
          </Popconfirm>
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
          <Typography.Title level={4} style={{ margin: 0 }}>结构化知识</Typography.Title>
          <Typography.Text type="secondary">查看与管理从源文档中抽取出的结构化知识条目，支持查询筛选、编辑与业务库同步</Typography.Text>
        </div>
      </div>

      {/* Stats (4 columns with sync context) */}
      <Row gutter={16} style={{ marginBottom: 16 }}>
        <Col span={6}>
          <Card size="small" styles={{ body: { padding: '14px 20px' } }}>
            <Statistic
              title="结构化知识条目"
              value={items.length}
              prefix={<DatabaseOutlined style={{ color: '#0E7490' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" styles={{ body: { padding: '14px 20px' } }}>
            <Statistic
              title="已同步业务库"
              value={syncedCount}
              prefix={<CloudUploadOutlined style={{ color: '#16A34A' }} />}
              valueStyle={{ color: '#16A34A', fontWeight: 600 }}
              suffix={<span style={{ fontSize: 13, color: '#64748B', fontWeight: 400 }}>/ {items.length}</span>}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" styles={{ body: { padding: '14px 20px' } }}>
            <Statistic
              title="来源文档"
              value={docs.length}
              prefix={<FileTextOutlined style={{ color: '#6366F1' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" styles={{ body: { padding: '14px 20px' } }}>
            <Statistic
              title="知识模板"
              value={templates.length}
              prefix={<TagOutlined style={{ color: '#D97706' }} />}
              valueStyle={{ color: '#0F172A', fontWeight: 600 }}
            />
          </Card>
        </Col>
      </Row>

      {/* Query Filter Toolbar: 同步按钮置于重置之后 */}
      <div style={{ padding: '14px 16px', background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 12, marginBottom: 16 }}>
        <Space size="middle" wrap style={{ width: '100%' }}>
          <Input
            placeholder="关键字 / 条目名称"
            prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
            style={{ width: 220, borderRadius: 99 }}
            value={inputFilters.keyword}
            onChange={e => setInputFilters(prev => ({ ...prev, keyword: e.target.value }))}
            onPressEnter={handleQuery}
            allowClear
          />
          <Select
            placeholder="知识模板"
            style={{ width: 180 }}
            value={inputFilters.templateId}
            onChange={val => setInputFilters(prev => ({ ...prev, templateId: val }))}
            allowClear
            options={templates.map(t => ({ value: t.id, label: t.name }))}
          />
          <Button type="primary" style={{ background: '#0E7490', borderRadius: 99 }} onClick={handleQuery}>
            查询
          </Button>
          <Button style={{ borderRadius: 99 }} icon={<ReloadOutlined />} onClick={handleReset}>
            重置
          </Button>
          <Button
            type="primary"
            icon={<CloudUploadOutlined />}
            style={{ background: '#0E7490', borderRadius: 99 }}
            loading={syncing}
            disabled={items.length === 0}
            onClick={handleToolbarSync}
          >
            {selectedRowKeys.length > 0 ? `同步 (已选 ${selectedRowKeys.length} 条)` : '同步'}
          </Button>
          {selectedRowKeys.length > 0 && (
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              已选择 <b style={{ color: '#0E7490' }}>{selectedRowKeys.length}</b> 项
            </Typography.Text>
          )}
        </Space>
      </div>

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
              rowSelection={{
                selectedRowKeys,
                onChange: (keys) => setSelectedRowKeys(keys),
              }}
              className="borderless-table"
              pagination={{
                defaultPageSize: 10,
                showSizeChanger: true,
                showTotal: total => `共 ${total} 条`,
              }}
              size="middle"
              onRow={(record) => ({ onClick: () => openDetail(record), style: { cursor: 'pointer' } })}
              scroll={{ y: 'calc(100vh - 440px)' }}
            />
          )}
        </Spin>
      </Card>

      {/* Detail drawer (with actual persistence) */}
      <Drawer
        title={
          <Space size={8}>
            <DatabaseOutlined style={{ color: '#0E7490' }} />
            <Typography.Text strong style={{ fontSize: 16 }}>{selected?.title || '知识条目详情'}</Typography.Text>
            {selected?.content?.item_key ? <Tag color="cyan" bordered={false} style={{ borderRadius: 99 }}>实体条目</Tag> : null}
          </Space>
        }
        width={780}
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        extra={
          <Button
            type="primary"
            icon={<SaveOutlined />}
            style={{ background: '#0E7490', borderRadius: 99 }}
            loading={savingItem}
            onClick={handleSave}
          >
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

            {/* Properties (editable) */}
            {Object.keys(properties).length > 0 && (
              <div style={{ marginBottom: 24 }}>
                <Typography.Title level={5} style={{ margin: '0 0 12px' }}>
                  模板属性 <Typography.Text type="secondary" style={{ fontSize: 13, fontWeight: 400 }}>（{Object.keys(properties).length} 项，可编辑）</Typography.Text>
                </Typography.Title>
                <Form layout="vertical" form={propForm}>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                    {Object.entries(properties).map(([pid]) => (
                      <Form.Item
                        key={pid}
                        name={pid}
                        label={<span style={{ fontSize: 12, color: '#0284C7', fontWeight: 500 }}>{tplPropertyLabels[pid] || pid}</span>}
                        style={{ marginBottom: 8, background: '#F0F9FF', border: '1px solid #E0F2FE', borderRadius: 10, padding: '10px 14px' }}
                      >
                        <Input.TextArea autoSize={{ minRows: 1, maxRows: 3 }} style={{ borderRadius: 6, fontSize: 13 }} />
                      </Form.Item>
                    ))}
                  </div>
                </Form>
              </div>
            )}

            {/* Catalog sections (editable) */}
            <div>
              <Typography.Title level={5} style={{ margin: '0 0 12px' }}>结构化内容</Typography.Title>
              <Form layout="vertical" form={form}>
                <Form.Item name="title" label={<span style={{ fontWeight: 600 }}>条目标题</span>} rules={[{ required: true, message: '请输入条目标题' }]}>
                  <Input style={{ borderRadius: 8 }} />
                </Form.Item>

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

      {/* 业务库同步结果弹窗 */}
      <Modal
        open={!!syncResult}
        title={<Space><CloudUploadOutlined style={{ color: '#0E7490' }} />知识同步结果</Space>}
        footer={<Button onClick={() => setSyncResult(null)}>知道了</Button>}
        onCancel={() => setSyncResult(null)}
        width={620}
      >
        {syncResult && (
          <div>
            <Alert
              type={syncResult.failed.length > 0 ? 'warning' : 'success'}
              showIcon
              message={syncResult.message}
              description={
                <div>
                  <div>目标表：{syncResult.target}｜批次：{syncResult.batch_id || '-'}</div>
                  <div>
                    条目 {syncResult.total} ｜ 新增 {syncResult.inserted} ｜ 更新 {syncResult.updated} ｜ 跳过 {syncResult.skipped} ｜ 失败 {syncResult.failed.length}
                  </div>
                </div>
              }
            />
            {syncResult.failed.length > 0 && (
              <div style={{ marginTop: 12, maxHeight: 200, overflowY: 'auto' }}>
                {syncResult.failed.map((f, i) => (
                  <div key={i} style={{ fontSize: 12, marginBottom: 4 }}>
                    <Typography.Text type="danger">[{f.title || f.id}]</Typography.Text>：{f.reason}
                  </div>
                ))}
              </div>
            )}
            {syncResult.preview.length > 0 && (
              <div style={{ marginTop: 12 }}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>同步预览（前 {syncResult.preview.length} 条）：</Typography.Text>
                <Table
                  size="small"
                  rowKey="id"
                  pagination={false}
                  style={{ marginTop: 8 }}
                  dataSource={syncResult.preview}
                  columns={[
                    { title: '名称', dataIndex: 'name', ellipsis: true },
                    { title: 'TYPE', dataIndex: 'type', width: 70 },
                    { title: 'CHILD_TYPE', dataIndex: 'child_type', width: 100 },
                    { title: 'CLASS', dataIndex: 'knowledge_class', width: 70 },
                    { title: '拼音码', dataIndex: 'spell_code', width: 110, ellipsis: true },
                    { title: '操作', dataIndex: 'op', width: 70 },
                  ]}
                />
              </div>
            )}
          </div>
        )}
      </Modal>
    </div>
  );
}

