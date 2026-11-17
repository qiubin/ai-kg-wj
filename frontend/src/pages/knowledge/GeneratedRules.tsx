import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  CheckOutlined,
  CloseOutlined,
  CloudUploadOutlined,
  FileSearchOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Col,
  Drawer,
  Empty,
  InputNumber,
  Modal,
  Popconfirm,
  Collapse,
  Row,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';

import {
  approveGeneratedRule,
  generateRuleDrafts,
  GeneratedRule,
  listGeneratedRules,
  rejectGeneratedRule,
  syncRulesToBusiness,
} from '../../api/knowledge';

/** Axios 错误 → 后端 detail 文案（类型守卫读取，不整体断言）。 */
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

interface TestCaseFinding {
  code?: string;
  name?: string;
  value?: string | number;
  dir?: string;
}

interface TestCaseShape {
  disclaimer: string;
  expected?: string;
  findings: TestCaseFinding[];
}

/** 后端 test_case 结构读取（守卫式，缺字段给安全默认值）。 */
function readTestCase(raw: Record<string, unknown>): TestCaseShape {
  const findings = Array.isArray(raw.findings) ? (raw.findings as TestCaseFinding[]) : [];
  return {
    disclaimer: typeof raw.disclaimer === 'string' ? raw.disclaimer : '',
    expected: typeof raw.expected === 'string' ? raw.expected : undefined,
    findings,
  };
}

const STATUS_META: Record<string, { color: string; label: string }> = {
  pending: { color: 'gold', label: '待审核' },
  stale: { color: 'volcano', label: '依据已变化，需复审' },
  active: { color: 'green', label: '已通过' },
  rejected: { color: 'default', label: '已拒绝' },
};

export default function GeneratedRules() {
  const [status, setStatus] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [items, setItems] = useState<GeneratedRule[]>([]);
  const [detail, setDetail] = useState<GeneratedRule | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      // 按病种分组展示，一次取全量（规则量级=每文档几条，无分页压力）
      const data = await listGeneratedRules({ status, page: 1, page_size: 500 });
      setItems(data.items || []);
    } catch (e) {
      message.error('加载规则草稿失败：' + errDetail(e));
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
      const stats = await generateRuleDrafts();
      message.success(
        `生成完成：疾病 ${stats.diseases ?? 0} 个，新建 ${stats.created ?? 0} 条，` +
          `标记复审 ${stats.staled ?? 0} 条，跳过 ${stats.skipped ?? 0} 条`,
      );
      void load();
    } catch (e) {
      message.error('生成失败：' + errDetail(e));
    } finally {
      setGenerating(false);
    }
  };

  const handleSync = async () => {
    setSyncing(true);
    try {
      const res = await syncRulesToBusiness({});
      message.success(
        `同步完成：规则 ${res.total} 条（新增 ${res.inserted ?? 0} / 更新 ${res.updated ?? 0}），` +
          `叶子 ${res.leaves ?? 0} 行，失效 ${res.invalidated ?? 0}`,
      );
    } catch (e) {
      message.error('同步失败：' + errDetail(e));
    } finally {
      setSyncing(false);
    }
  };

  const handleApprove = async (rule: GeneratedRule, body?: { min_hit?: number; drop_leaf_index?: number }) => {
    try {
      await approveGeneratedRule(rule.id, body);
      message.success(`已通过：${rule.disease_name}`);
      void load();
    } catch (e) {
      message.error(errDetail(e) || '审批失败');
    }
  };

  const handleReject = async (rule: GeneratedRule) => {
    Modal.confirm({
      title: `拒绝规则：${rule.disease_name}`,
      content: '拒绝后该组合不再出现（重新生成时若依据变化会重新进入待审）。',
      onOk: async () => {
        try {
          await rejectGeneratedRule(rule.id, '人工拒绝');
          message.success('已拒绝');
          void load();
        } catch (e) {
          message.error(errDetail(e) || '操作失败');
        }
      },
    });
  };

  const groups = useMemo(() => {
    const map = new Map<string, { key: string; diseaseCode: string; diseaseName: string; rules: GeneratedRule[]; pending: number; stale: number; active: number; rejected: number }>();
    for (const r of items) {
      const key = `${r.disease_code}|${r.disease_name}`;
      let g = map.get(key);
      if (!g) {
        g = { key, diseaseCode: r.disease_code, diseaseName: r.disease_name, rules: [], pending: 0, stale: 0, active: 0, rejected: 0 };
        map.set(key, g);
      }
      g.rules.push(r);
      if (r.status === 'pending') g.pending += 1;
      else if (r.status === 'stale') g.stale += 1;
      else if (r.status === 'active') g.active += 1;
      else if (r.status === 'rejected') g.rejected += 1;
    }
    // 待审多的病种排前
    return [...map.values()].sort((a, b) => b.pending - a.pending || b.stale - a.stale);
  }, [items]);

  const columns = [
    {
      title: '组合条件（同时满足）',
      dataIndex: 'condition_text',
      key: 'condition',
      render: (text: string, r: GeneratedRule) => (
        <Space direction="vertical" size={2}>
          <span>{text}</span>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            命中门槛：至少 {r.min_hit} 项
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 130,
      render: (s: string) => <Tag color={STATUS_META[s]?.color || 'default'}>{STATUS_META[s]?.label || s}</Tag>,
    },
    { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 170 },
    {
      title: '操作',
      key: 'actions',
      width: 220,
      render: (_: unknown, r: GeneratedRule) => (
        <Space>
          <Button size="small" icon={<FileSearchOutlined />} onClick={() => setDetail(r)}>
            详情
          </Button>
          {(r.status === 'pending' || r.status === 'stale') && (
            <>
              <Popconfirm title="通过该组合规则？" onConfirm={() => handleApprove(r)}>
                <Button size="small" type="primary" icon={<CheckOutlined />}>
                  通过
                </Button>
              </Popconfirm>
              <Button size="small" danger icon={<CloseOutlined />} onClick={() => handleReject(r)}>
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
      title="组合规则草稿"
      extra={
        <Space>
          <Select
            allowClear
            placeholder="状态筛选"
            style={{ width: 160 }}
            value={status}
            onChange={(v) => {
              setStatus(v);
            }}
            options={Object.entries(STATUS_META).map(([value, m]) => ({ value, label: m.label }))}
          />
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>
            刷新
          </Button>
          <Popconfirm
            title="从已审依据边重新生成规则草稿？"
            description="幂等：内容未变的草稿跳过，依据变化的已批规则标记复审。"
            onConfirm={handleGenerate}
          >
            <Button type="primary" icon={<ThunderboltOutlined />} loading={generating}>
              生成草稿
            </Button>
          </Popconfirm>
          <Popconfirm
            title="同步已批规则到业务库？"
            description="写入 zycdss.kg_rules / kg_rule_leaves（表不存在会自动创建）；已失效规则置 VALID_FLAG=0。"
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
        message="按病种分组：每个病种的组合规则（条件、门槛、倍数）来自它自己的指南依据，逐病种审批。"
        description="审批时允许删减叶子、调整命中门槛；不允许新增条件（保证每个条件可回溯指南引句）。通过后由同步链路推送业务库。"
      />
      {groups.length === 0 && !loading ? (
        <Empty description="暂无规则草稿：文档抽取完成且有已审依据边后自动生成，或点右上角手动生成" />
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
                {g.rejected > 0 && <Tag>已拒 {g.rejected}</Tag>}
              </Space>
            ),
            children: (
              <Table
                rowKey="id"
                size="small"
                columns={columns}
                dataSource={g.rules}
                pagination={false}
              />
            ),
          }))}
        />
      )}

      <Drawer
        title={detail ? `${detail.disease_name}（${detail.disease_code}）` : ''}
        width={680}
        open={!!detail}
        onClose={() => setDetail(null)}
      >
        {detail && (
          <Spin spinning={false}>
            <Space direction="vertical" size={16} style={{ width: '100%' }}>
              <div>
                <Typography.Title level={5}>组合条件</Typography.Title>
                {detail.condition.leaves.map((leaf, i) => (
                  <Row key={i} align="middle" gutter={8} style={{ marginBottom: 4 }}>
                    <Col flex="auto">
                      <Tag color="cyan">{leaf.lab_name}（{leaf.lab_code}）</Tag>
                      <Tag color="blue">{leaf.judgment_text || leaf.judgment?.kind}</Tag>
                      {leaf.standard_id ? (
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          依据标准 {leaf.standard_id}
                        </Typography.Text>
                      ) : null}
                    </Col>
                    <Col>
                      {(detail.status === 'pending' || detail.status === 'stale') && detail.condition.leaves.length > 2 && (
                        <Popconfirm
                          title="删除该叶子？"
                          onConfirm={async () => {
                            await handleApprove(detail, { drop_leaf_index: i });
                            setDetail(null);
                          }}
                        >
                          <Button size="small" danger icon={<CloseOutlined />}>删叶并通过</Button>
                        </Popconfirm>
                      )}
                    </Col>
                  </Row>
                ))}
                <Space style={{ marginTop: 8 }} align="center">
                  <span>命中门槛：</span>
                  <InputNumber
                    min={2}
                    max={detail.condition.leaves.length}
                    defaultValue={detail.min_hit}
                    onChange={(v) => {
                      setDetail({ ...detail, min_hit: v || detail.min_hit });
                    }}
                  />
                  <span>（至少命中几项算触发）</span>
                </Space>
                {(detail.status === 'pending' || detail.status === 'stale') && (
                  <Button
                    type="primary"
                    style={{ marginTop: 12 }}
                    onClick={() => {
                      void handleApprove(detail, { min_hit: detail.min_hit });
                      setDetail(null);
                    }}
                  >
                    按此门槛通过
                  </Button>
                )}
              </div>
              <div>
                <Typography.Title level={5}>指南引句（血缘）</Typography.Title>
                {detail.evidence_texts.length ? (
                  detail.evidence_texts.map((t, i) => (
                    <Typography.Paragraph key={i} style={{ background: '#fafafa', padding: 8 }} copyable>
                      {t}
                    </Typography.Paragraph>
                  ))
                ) : (
                  <Typography.Text type="warning">无引句（该规则不应被通过）</Typography.Text>
                )}
              </div>
              {detail.llm_reason && (
                <div>
                  <Typography.Title level={5}>LLM 组合理由（仅供参考）</Typography.Title>
                  <Typography.Paragraph>{detail.llm_reason}</Typography.Paragraph>
                </div>
              )}
              {detail.test_case && (
                <div>
                  <Typography.Title level={5}>触发示例（假想数据）</Typography.Title>
                  <Typography.Paragraph type="secondary">
                    {readTestCase(detail.test_case).disclaimer}
                  </Typography.Paragraph>
                  <pre style={{ background: '#f6f8fa', padding: 8, fontSize: 12 }}>
                    {JSON.stringify(readTestCase(detail.test_case).findings, null, 2)}
                  </pre>
                </div>
              )}
            </Space>
          </Spin>
        )}
      </Drawer>
    </Card>
  );
}
