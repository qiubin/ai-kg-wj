import {
  DeleteOutlined,
  EditOutlined,
  LinkOutlined,
  PlusOutlined,
  QuestionCircleOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import {
  Alert,
  AutoComplete,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  deleteDictBinding,
  listDictBindings,
  saveDictBinding,
  type DictBindingRow,
  type DictBindingsPayload,
  type DictIdentity,
} from '../../api/knowledge';
import { tableDetailColumn } from '../../components/TableDetails';

/**
 * 字典绑定（类 → 字典）。
 *
 * 这里是「哪个类去哪个字典里找码」的唯一配置面：表里没有的类不挂码
 * （治疗方案、评估表单这类本来就没有字典）。同一 category 下的类共用一本
 * 字典，改字典会一起变更——页面上会提示受影响的类。
 */
const CATEGORY_LABEL: Record<string, string> = {
  disease: '疾病',
  drug: '药品',
  symptom: '症状',
  lab: '检验项目',
  lab_subitem: '检验子项',
  exam: '检查项目',
  exam_basis: '检查所见（本地）',
  treatment: '治疗',
  procedure: '手术操作',
  tcm: '中医',
};

function categoryText(category: string) {
  const label = CATEGORY_LABEL[category];
  return label ? `${label}（${category}）` : category;
}

interface BindingFormValues {
  class_code: string;
  category: string;
  dict_code?: string;
  enabled: boolean;
}

export function DictBindings() {
  const [payload, setPayload] = useState<DictBindingsPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [keyword, setKeyword] = useState('');
  const [categoryFilter, setCategoryFilter] = useState<string | undefined>(undefined);
  const [editing, setEditing] = useState<{ mode: 'create' | 'edit'; row?: DictBindingRow } | null>(null);
  const [form] = Form.useForm<BindingFormValues>();

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      setPayload(await listDictBindings());
    } catch {
      message.error('字典绑定加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const rows = payload?.bindings ?? [];

  const filtered = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return rows.filter((row) => {
      if (categoryFilter && row.category !== categoryFilter) return false;
      if (!q) return true;
      return (
        row.class_code.toLowerCase().includes(q) ||
        row.class_name.toLowerCase().includes(q) ||
        row.dict_code.toLowerCase().includes(q) ||
        row.dict_name.toLowerCase().includes(q) ||
        row.category.toLowerCase().includes(q)
      );
    });
  }, [rows, keyword, categoryFilter]);

  // 编辑某行时，同 category 的兄弟类会被连带改字典——先在弹窗里说清。
  const siblings = useMemo(() => {
    if (!editing?.row) return [];
    return rows.filter(
      (row) => row.category === editing.row!.category && row.class_code !== editing.row!.class_code,
    );
  }, [rows, editing]);

  const identityOf = useCallback(
    (dictCode: string): DictIdentity | undefined =>
      (payload?.options.identities ?? []).find((item) => item.dict_code === dictCode),
    [payload],
  );

  const openCreate = (classCode = '') => {
    form.setFieldsValue({ class_code: classCode, category: undefined, dict_code: '', enabled: true });
    setEditing({ mode: 'create' });
  };

  const openEdit = (row: DictBindingRow) => {
    form.setFieldsValue({
      class_code: row.class_code,
      category: row.category,
      dict_code: row.dict_code,
      enabled: row.enabled,
    });
    setEditing({ mode: 'edit', row });
  };

  const submit = async () => {
    const values = await form.validateFields();
    const identity = identityOf(values.dict_code || '');
    setSaving(true);
    try {
      const saved = await saveDictBinding(values.class_code.trim(), {
        category: values.category.trim(),
        dict_code: values.dict_code || '',
        dict_table: identity?.dict_table || '',
        dict_name: identity?.dict_name || '',
        dict_seq: identity?.dict_seq || '',
        enabled: values.enabled,
      });
      const siblingNote = saved.affected_siblings
        ? `，同类别 ${saved.affected_siblings} 个类一并更新`
        : '';
      message.success(`已保存「${saved.class_code}」${siblingNote}`);
      setEditing(null);
      await reload();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      message.error(detail || '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const toggleEnabled = async (row: DictBindingRow, enabled: boolean) => {
    try {
      await saveDictBinding(row.class_code, {
        category: row.category,
        dict_code: row.dict_code,
        dict_table: row.dict_table,
        dict_name: row.dict_name,
        dict_seq: row.dict_seq,
        enabled,
      });
      await reload();
    } catch {
      message.error('更新失败');
    }
  };

  const remove = async (row: DictBindingRow) => {
    try {
      await deleteDictBinding(row.class_code);
      message.success(`已删除「${row.class_code}」的绑定`);
      await reload();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      message.error(detail || '删除失败');
    }
  };

  const stats = payload?.stats;

  const columns = [
    {
      title: '类',
      dataIndex: 'class_code',
      width: 190,
      render: (_: unknown, row: DictBindingRow) => (
        <Space size={4} wrap>
          <Typography.Text strong>{row.class_code}</Typography.Text>
          {row.class_name && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{row.class_name}</Typography.Text>
          )}
          {!row.in_graph && (
            <Tooltip title="图谱元模型里没有这个类，是历史 label 别名；保留只为兼容旧数据">
              <Tag bordered={false} color="default">历史别名</Tag>
            </Tooltip>
          )}
        </Space>
      ),
    },
    {
      title: '字典类别',
      dataIndex: 'category',
      width: 170,
      render: (value: string) => <Tag bordered={false} color="blue">{categoryText(value)}</Tag>,
    },
    {
      title: '挂的字典',
      width: 260,
      render: (_: unknown, row: DictBindingRow) =>
        row.dict_code ? (
          <Space direction="vertical" size={0}>
            <Typography.Text>{row.dict_name || row.dict_code}</Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {row.dict_code} · {row.dict_table || '—'}
            </Typography.Text>
          </Space>
        ) : (
          <Space direction="vertical" size={0}>
            <Typography.Text type="warning">不挂码</Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              该类别没有业务字典（本地字典 / 未接入）
            </Typography.Text>
          </Space>
        ),
    },
    {
      title: '字典词条',
      dataIndex: 'terms',
      width: 100,
      align: 'right' as const,
      render: (value: number) =>
        value ? <Typography.Text>{value.toLocaleString()}</Typography.Text>
          : <Typography.Text type="secondary">0</Typography.Text>,
    },
    {
      title: '参与匹配',
      width: 100,
      align: 'center' as const,
      render: (_: unknown, row: DictBindingRow) =>
        row.matchable ? (
          <Tag bordered={false} color="green">参与</Tag>
        ) : (
          <Tooltip title="dict_code 为空：该 category 的词条不进自动机，节点不会自动挂码">
            <Tag bordered={false}>不参与</Tag>
          </Tooltip>
        ),
    },
    {
      title: '启用',
      width: 80,
      align: 'center' as const,
      render: (_: unknown, row: DictBindingRow) => (
        <Switch
          size="small"
          checked={row.enabled}
          onChange={(checked) => void toggleEnabled(row, checked)}
        />
      ),
    },
    {
      title: '来源',
      dataIndex: 'source',
      width: 80,
      align: 'center' as const,
      render: (value: string) =>
        value === 'builtin'
          ? <Typography.Text type="secondary">内置</Typography.Text>
          : <Typography.Text>自建</Typography.Text>,
    },
    {
      title: '操作',
      width: 150,
      align: 'center' as const,
      render: (_: unknown, row: DictBindingRow) => (
        <Space size={2}>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(row)}>
            编辑
          </Button>
          {row.source === 'user' ? (
            <Popconfirm
              title={`删除「${row.class_code}」的绑定？`}
              description="删除后这个类不再挂码（内置绑定只能停用）"
              okText="删除"
              okType="danger"
              cancelText="取消"
              onConfirm={() => void remove(row)}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />}>删除</Button>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ];

  return (
    <>
      <Card size="small">
        <div style={{ marginBottom: 12 }}>
          <Space size={6}>
            <Typography.Title level={5} style={{ margin: 0 }}>字典绑定</Typography.Title>
            <Tooltip title="类 → 字典：抽取时节点名只在这个类对应的字典词条里找码。没绑定的类不挂码（缺码属设计如此，不是缺陷）。同一字典类别下的类共用一本字典，改会一起改。">
              <QuestionCircleOutlined style={{ color: '#94A3B8', cursor: 'help' }} />
            </Tooltip>
          </Space>
        </div>

        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message={
            <Space size={16} wrap>
              <span>元模型类 <b>{stats?.graph_classes ?? '—'}</b></span>
              <span>已绑定 <b>{stats?.bound_classes ?? '—'}</b></span>
              <span>参与匹配 <b>{stats?.matchable_classes ?? '—'}</b></span>
              <span>未绑定 <b>{stats?.unbound_classes ?? '—'}</b></span>
              <span>字典词条 <b>{(stats?.terms ?? 0).toLocaleString()}</b></span>
              <span>历史别名行 <b>{stats?.alias_rows ?? '—'}</b></span>
            </Space>
          }
        />

        <div style={{ marginBottom: 12 }}>
          <Space wrap size={[6, 6]}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>类别汇总：</Typography.Text>
            {(payload?.categories ?? []).map((category) => (
              <Tag
                key={category.category}
                bordered={false}
                color={category.matchable ? 'geekblue' : 'default'}
                style={{ cursor: 'pointer' }}
                onClick={() => setCategoryFilter(
                  categoryFilter === category.category ? undefined : category.category,
                )}
              >
                {categoryText(category.category)} → {category.dict_code || '不挂码'}
                （{category.terms.toLocaleString()} 词条 / {category.classes.length} 类）
              </Tag>
            ))}
          </Space>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginBottom: 12 }}>
          <Space>
            <Input.Search
              allowClear
              placeholder="搜索类 / 字典"
              style={{ width: 220 }}
              onSearch={setKeyword}
              onChange={(e) => !e.target.value && setKeyword('')}
            />
            <Select
              allowClear
              placeholder="按字典类别筛选"
              style={{ width: 190 }}
              value={categoryFilter}
              onChange={setCategoryFilter}
              options={(payload?.options.categories ?? []).map((c) => ({
                value: c,
                label: categoryText(c),
              }))}
            />
          </Space>
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void reload()}>刷新</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreate()}>新增绑定</Button>
          </Space>
        </div>

        <Table
          size="small"
          rowKey="class_code"
          loading={loading}
          dataSource={filtered}
          pagination={{ pageSize: 20, showSizeChanger: false, showTotal: (t) => `共 ${t} 个类` }}
          columns={[...columns, tableDetailColumn<DictBindingRow>({
            label: '说明',
            title: row => `绑定说明 · ${row.class_name || row.class_code}`,
            content: row => (
              <Space orientation="vertical" size={8}>
                <Typography.Text type="secondary">
                  抽取时，label = {row.class_code} 的节点只会在 category = {row.category} 的词条里找码
                  {row.dict_code ? `；命中后写 kg_nodes.dict_code = ${row.dict_code}` : '；当前不写字典身份'}
                </Typography.Text>
                {row.dict_table ? (
                  <Typography.Text type="secondary">
                    同步回业务库时按 {row.dict_table} 查 DICT_ID（{row.dict_code} / seq {row.dict_seq || '—'}）
                  </Typography.Text>
                ) : null}
              </Space>
            ),
          })]}
        />

        {(payload?.unbound.length ?? 0) > 0 && (
          <div style={{ marginTop: 16 }}>
            <Space size={6} style={{ marginBottom: 8 }}>
              <Typography.Text strong>未绑定的类</Typography.Text>
              <Tooltip title="这些类在图谱元模型里，但没有字典。多数是自由文本节点（治疗方案、评估表单…），缺码是正常的；中药成分这类确实需要挂码的，点「新增绑定」补上。">
                <QuestionCircleOutlined style={{ color: '#94A3B8', cursor: 'help' }} />
              </Tooltip>
            </Space>
            <Space wrap size={[6, 6]}>
              {payload?.unbound.map((item) => (
                <Button
                  key={item.class_code}
                  size="small"
                  icon={<LinkOutlined />}
                  onClick={() => openCreate(item.class_code)}
                >
                  {item.class_code}
                  {item.class_name ? `（${item.class_name}）` : ''}
                </Button>
              ))}
            </Space>
          </div>
        )}
      </Card>

      <Modal
        open={editing !== null}
        title={editing?.mode === 'create' ? '新增字典绑定' : `编辑字典绑定 · ${editing?.row?.class_code ?? ''}`}
        onCancel={() => setEditing(null)}
        onOk={() => void submit()}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        width={560}
      >
        <Form form={form} layout="vertical" initialValues={{ enabled: true }}>
          <Form.Item
            name="class_code"
            label="类编码"
            rules={[{ required: true, message: '请输入类编码，如 Component' }]}
            extra="图谱元模型里的类编码（kg_node_classes.class_code）；历史别名也可以填"
          >
            <Input placeholder="如 Component / TcmPrescription" disabled={editing?.mode === 'edit'} />
          </Form.Item>

          <Form.Item
            name="category"
            label="字典类别"
            rules={[{ required: true, message: '请选择或输入字典类别' }]}
            extra="决定去哪个词条池里找码（nlp_lexicon_terms.category）"
          >
            <AutoComplete
              placeholder="选择或输入，如 disease / tcm"
              options={(payload?.options.categories ?? []).map((c) => ({
                value: c,
                label: categoryText(c),
              }))}
              filterOption={(input, option) =>
                String(option?.value ?? '').toLowerCase().includes(input.toLowerCase())}
            />
          </Form.Item>

          <Form.Item
            name="dict_code"
            label="挂的字典"
            extra="留空 = 不挂业务码（本地字典或未接入的字典，如 exam_basis / tcm）"
          >
            <AutoComplete
              allowClear
              placeholder="选择字典，如 ICD10_DICT"
              options={(payload?.options.identities ?? []).map((identity) => ({
                value: identity.dict_code,
                label: `${identity.dict_name}（${identity.dict_code} · ${identity.dict_table}）`,
              }))}
              filterOption={(input, option) =>
                String(option?.value ?? '').toLowerCase().includes(input.toLowerCase())
                || String(option?.label ?? '').includes(input)}
            />
          </Form.Item>

          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>

          {editing?.mode === 'edit' && siblings.length > 0 && (
            <Alert
              type="warning"
              showIcon
              message={`同类别还有 ${siblings.length} 个类共用这本字典`}
              description={
                <>
                  <div>
                    该类别下的类：{siblings.map((s) => s.class_code).join('、')}。
                    改「挂的字典」会一起变更（同一类别只能有一本字典）；只改「启用」不影响它们。
                  </div>
                  <div style={{ marginTop: 4 }}>
                    想给个别类单独换字典，先把它改成别的「字典类别」。
                  </div>
                </>
              }
            />
          )}
        </Form>
      </Modal>
    </>
  );
}
