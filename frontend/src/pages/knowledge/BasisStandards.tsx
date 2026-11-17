import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  CheckOutlined,
  CloseOutlined,
  CloudUploadOutlined,
  EditOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Collapse,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  BasisStandard,
  JudgmentKind,
  StandardJudgment,
  approveBasisStandard,
  generateBasisStandards,
  listBasisStandards,
  rejectBasisStandard,
  syncStandardsToBusiness,
  updateStandardJudgment,
} from '../../api/knowledge';

const STATUS_META: Record<string, { color: string; label: string }> = {
  pending: { color: 'gold', label: '待审' },
  stale: { color: 'volcano', label: '依据已变化，需复审' },
  active: { color: 'green', label: '已通过' },
  rejected: { color: 'default', label: '已拒绝' },
};

const KIND_LABEL: Record<JudgmentKind, string> = {
  direction: '方向',
  percentile: '百分位',
  uln_multiplier: '超上限倍数',
  absolute: '绝对值',
};

interface JudgmentFormValues {
  kind: JudgmentKind;
  direction?: string;
  percentile?: number;
  multiplier?: number;
  operator?: string;
  value?: number;
  unit?: string;
}

export default function BasisStandards() {
  const [status, setStatus] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [items, setItems] = useState<BasisStandard[]>([]);
  const [editing, setEditing] = useState<BasisStandard | null>(null);
  const [form] = Form.useForm<JudgmentFormValues>();

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listBasisStandards({ status, page: 1, page_size: 500 });
      setItems(data.items || []);
    } catch (e) {
      message.error('加载依据标准失败：' + errDetail(e));
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleGenerate = async () => {
    setGenerating(true);
    try {
      const stats = await generateBasisStandards();
      message.success(
        `起草完成：依据边 ${stats.edges ?? 0} 条，新建 ${stats.created ?? 0}，` +
          `标记复审 ${stats.staled ?? 0}，跳过 ${stats.skipped ?? 0}`,
      );
      void load();
    } catch (e) {
      message.error('起草失败：' + errDetail(e));
    } finally {
      setGenerating(false);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    try {
      const res = await syncStandardsToBusiness({});
      message.success(
        `同步完成：标准 ${res.total} 条（新增 ${res.inserted ?? 0} / 更新 ${res.updated ?? 0}），` +
          `失效 ${res.invalidated ?? 0}`,
      );
    } catch (e) {
      message.error('同步失败：' + errDetail(e));
    } finally {
      setSyncing(false);
    }
  };

  const openEdit = (s: BasisStandard) => {
    setEditing(s);
    const j = s.judgment;
    form.setFieldsValue({
      kind: j.kind,
      direction: j.direction,
      percentile: j.percentile,
      multiplier: j.multiplier,
      operator: j.operator || '>',
      value: j.value,
      unit: j.unit,
    });
  };

  const handleSaveJudgment = async () => {
    if (!editing) return;
    const values = await form.validateFields();
    const judgment: StandardJudgment = { kind: values.kind };
    if (values.kind === 'direction') judgment.direction = values.direction;
    if (values.kind === 'percentile') judgment.percentile = values.percentile;
    if (values.kind === 'uln_multiplier') judgment.multiplier = values.multiplier;
    if (values.kind === 'absolute') {
      judgment.operator = values.operator;
      judgment.value = values.value;
      judgment.unit = values.unit;
    }
    try {
      await updateStandardJudgment(editing.id, judgment);
      message.success('判定口径已更新（回到待审）');
      setEditing(null);
      void load();
    } catch (e) {
      message.error(errDetail(e) || '更新失败');
    }
  };

  const handleApprove = async (s: BasisStandard) => {
    try {
      await approveBasisStandard(s.id);
      message.success(`已通过：${s.disease_name} · ${s.item_name}`);
      void load();
    } catch (e) {
      message.error(errDetail(e) || '审批失败');
    }
  };

  const handleReject = async (s: BasisStandard) => {
    Modal.confirm({
      title: `拒绝标准：${s.disease_name} · ${s.item_name}`,
      content: '拒绝后该判定标准不再生效（依据边变化重新起草时会再次进入待审）。',
      onOk: async () => {
        try {
          await rejectBasisStandard(s.id, '人工拒绝');
          message.success('已拒绝');
          void load();
        } catch (e) {
          message.error(errDetail(e) || '操作失败');
        }
      },
    });
  };

  const groups = useMemo(() => {
    const map = new Map<
      string,
      { key: string; diseaseCode: string; diseaseName: string; rows: BasisStandard[]; pending: number; stale: number; active: number }
    >();
    for (const s of items) {
      const key = `${s.disease_code}|${s.disease_name}`;
      let g = map.get(key);
      if (!g) {
        g = { key, diseaseCode: s.disease_code, diseaseName: s.disease_name, rows: [], pending: 0, stale: 0, active: 0 };
        map.set(key, g);
      }
      g.rows.push(s);
      if (s.status === 'pending') g.pending += 1;
      else if (s.status === 'stale') g.stale += 1;
      else if (s.status === 'active') g.active += 1;
    }
    return [...map.values()].sort((a, b) => b.pending - a.pending || b.stale - a.stale);
  }, [items]);

  const columns = [
    {
      title: '项目',
      key: 'item',
      width: 220,
      render: (_: unknown, s: BasisStandard) => (
        <Space direction="vertical" size={0}>
          <Space size={4}>
            <Tag color={s.item_kind === 'lab' ? 'geekblue' : 'cyan'}>{s.item_kind === 'lab' ? '检验' : '检查'}</Tag>
            <span>{s.item_name}</span>
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{s.item_code}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '判定口径',
      dataIndex: 'judgment_text',
      key: 'judgment',
      width: 190,
      render: (text: string, s: BasisStandard) => (
        <Space direction="vertical" size={0}>
          <span style={{ fontWeight: 600 }}>{text}</span>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{KIND_LABEL[s.judgment.kind]}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '指南引句（血缘）',
      dataIndex: 'evidence_text',
      key: 'evidence',
      ellipsis: true,
      render: (text: string, s: BasisStandard) => (
        <Space direction="vertical" size={0}>
          <Typography.Text ellipsis={{ tooltip: text }} style={{ maxWidth: 360 }}>{text || '（无引句）'}</Typography.Text>
          {s.source_name && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>《{s.source_name}》</Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 120,
      render: (s: string) => <Tag color={STATUS_META[s]?.color || 'default'}>{STATUS_META[s]?.label || s}</Tag>,
    },
    {
      title: '操作',
      key: 'actions',
      width: 230,
      render: (_: unknown, s: BasisStandard) => (
        <Space>
          <Button size="small" icon={<EditOutlined />} onClick={() => openEdit(s)}>
            改口径
          </Button>
          {(s.status === 'pending' || s.status === 'stale') && (
            <>
              <Popconfirm title={`通过：${s.item_name} 的判定口径？`} onConfirm={() => handleApprove(s)}>
                <Button size="small" type="primary" icon={<CheckOutlined />}>
                  通过
                </Button>
              </Popconfirm>
              <Button size="small" danger icon={<CloseOutlined />} onClick={() => handleReject(s)}>
                拒绝
              </Button>
            </>
          )}
        </Space>
      ),
    },
  ];

  return (
    <Card
      title="检验检查依据标准"
      extra={
        <Space>
          <Select
            allowClear
            placeholder="状态筛选"
            style={{ width: 160 }}
            value={status}
            onChange={(v) => setStatus(v)}
            options={Object.entries(STATUS_META).map(([value, m]) => ({ value, label: m.label }))}
          />
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>
            刷新
          </Button>
          <Popconfirm
            title="从已审依据边重新起草判定标准？"
            description="幂等：口径未变跳过，依据边语义变化的标准标记复审。"
            onConfirm={handleGenerate}
          >
            <Button type="primary" icon={<ThunderboltOutlined />} loading={generating}>
              起草标准
            </Button>
          </Popconfirm>
          <Popconfirm
            title="同步已批标准到业务库？"
            description="写入 zycdss.kg_standards（表不存在会自动创建）；已失效标准置 VALID_FLAG=0。"
            onConfirm={handleSync}
          >
            <Button icon={<CloudUploadOutlined />} loading={syncing}>
              同步业务库
            </Button>
          </Popconfirm>
        </Space>
      }
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="依据标准 = 病种 × 检验/检查项目 × 判定口径（怎么判才算依据成立），从指南引句自动起草、人工可改可审。"
        description="四种口径：方向（升高/降低/阳性/阴性）；百分位（> 参考上限第99百分位）；倍数（> N×参考上限）；绝对值（指南写死的数值+单位）。方向/百分位/倍数的判定基数 = 患者当次 LIS 自带参考上限，本系统不存参考范围数值。"
      />
      {groups.length === 0 && !loading ? (
        <Empty description="暂无依据标准：文档抽取完成且有已审依据边后自动起草，或点右上角手动起草" />
      ) : (
        <Collapse
          defaultActiveKey={groups.filter((g) => g.pending > 0).map((g) => g.key)}
          items={groups.map((g) => ({
            key: g.key,
            label: (
              <Space wrap>
                <span style={{ fontWeight: 600 }}>{g.diseaseName}</span>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{g.diseaseCode}</Typography.Text>
                {g.pending > 0 && <Tag color="gold">待审 {g.pending}</Tag>}
                {g.stale > 0 && <Tag color="volcano">复审 {g.stale}</Tag>}
                {g.active > 0 && <Tag color="green">已批 {g.active}</Tag>}
              </Space>
            ),
            children: (
              <Table rowKey="id" size="small" columns={columns} dataSource={g.rows} pagination={false} />
            ),
          }))}
        />
      )}

      <Modal
        title={editing ? `修改判定口径：${editing.disease_name} · ${editing.item_name}` : ''}
        open={!!editing}
        onOk={handleSaveJudgment}
        onCancel={() => setEditing(null)}
        destroyOnClose
      >
        {editing && (
          <>
            <Typography.Paragraph type="secondary">
              指南引句：{editing.evidence_text || '（无）'}
            </Typography.Paragraph>
            <Form form={form} layout="vertical">
              <Form.Item name="kind" label="判定口径类型" rules={[{ required: true }]}>
                <Select
                  options={[
                    { value: 'direction', label: '方向（升高/降低/阳性/阴性）' },
                    { value: 'percentile', label: '百分位（> 参考上限第 N 百分位）' },
                    { value: 'uln_multiplier', label: '倍数（> N× 参考上限，N 2-10）' },
                    { value: 'absolute', label: '绝对值（指南写死的数值）' },
                  ]}
                />
              </Form.Item>
              <Form.Item noStyle shouldUpdate={(a, b) => a.kind !== b.kind}>
                {({ getFieldValue }) => {
                  const kind = getFieldValue('kind');
                  if (kind === 'direction') {
                    return (
                      <Form.Item name="direction" label="方向" rules={[{ required: true, message: '必选' }]}>
                        <Select
                          options={[
                            { value: 'HIGH', label: '升高' },
                            { value: 'LOW', label: '降低' },
                            { value: 'POS', label: '阳性' },
                            { value: 'NEG', label: '阴性' },
                          ]}
                        />
                      </Form.Item>
                    );
                  }
                  if (kind === 'percentile') {
                    return (
                      <Form.Item name="percentile" label="百分位（50-99）" rules={[{ required: true, message: '必填' }]}>
                        <InputNumber min={50} max={99} precision={0} style={{ width: 140 }} />
                      </Form.Item>
                    );
                  }
                  if (kind === 'uln_multiplier') {
                    return (
                      <Form.Item name="multiplier" label="倍数 N（2-10）" rules={[{ required: true, message: '必填' }]}>
                        <InputNumber min={2} max={10} precision={0} style={{ width: 140 }} />
                      </Form.Item>
                    );
                  }
                  if (kind === 'absolute') {
                    return (
                      <Space align="baseline" wrap>
                        <Form.Item name="operator" label="操作符" rules={[{ required: true }]}>
                          <Select style={{ width: 90 }} options={['>', '>=', '<', '<='].map((v) => ({ value: v, label: v }))} />
                        </Form.Item>
                        <Form.Item name="value" label="数值" rules={[{ required: true, message: '必填' }]}>
                          <InputNumber style={{ width: 140 }} />
                        </Form.Item>
                        <Form.Item name="unit" label="单位">
                          <Input style={{ width: 110 }} placeholder="ng/mL" />
                        </Form.Item>
                      </Space>
                    );
                  }
                  return null;
                }}
              </Form.Item>
            </Form>
          </>
        )}
      </Modal>
    </Card>
  );
}

/** Axios 错误 → 后端 detail 文案（守卫式读取）。 */
function errDetail(e: unknown): string {
  if (e && typeof e === 'object' && 'response' in e) {
    const resp = (e as { response?: unknown }).response;
    if (resp && typeof resp === 'object' && 'data' in resp) {
      const data = (resp as { data?: unknown }).data;
      if (data && typeof data === 'object' && 'detail' in data) {
        const detail = (data as { detail?: unknown }).detail;
        if (typeof detail === 'string' && detail) return detail;
      }
    }
  }
  return e instanceof Error ? e.message : String(e);
}
