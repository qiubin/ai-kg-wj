import { useEffect, useState, useRef } from 'react';
import { Link } from 'react-router-dom';
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Form,
  InputNumber,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
} from 'antd';
import { failure, request } from './client';

interface InputFieldMeta {
  label: string;
  unit: string;
  source: string;
  type: 'number' | 'boolean' | 'enum';
  options?: string[];
}

interface GoldenRuleItem {
  status: string; version: string; published: boolean;
  id: string;
  module: string;
  module_label: string;
  category: string;
  target_disease_name?: string;
  target_disease_code?: string;
  severity: 'CRITICAL' | 'HIGH' | 'RECOMMEND';
  grade: string;
  title: string;
  hemodynamic_subtype: string;
  heart_function_stage: string;
  care_setting: string;
  polarity: string;
  population: string;
  required_inputs: string[];
  logic_summary: string;
  action: string;
  blockers: string[];
  claims: {
    name: string; passed: boolean;
    candidates: {edge_id:string; target:string; reason:string; quote:string; doc_id:string; page:number|null}[];
    passages: {doc_id:string; page:number|null; excerpt:string; eligible:boolean}[];
  }[];
  bound_edges: { edge_id: string; relation_type: string; target: string; status: string }[];
  bound_quotes: { doc_id: string; page_no: number | null; quote: string }[];
  bound_codes: { term: string; code: string; label: string }[];
}

interface PresetCase {
  id: string;
  name: string;
  description: string;
  inputs: Record<string, unknown>;
}

interface GoldenOverview {
  disease_code: string;
  disease_name: string;
  rules: GoldenRuleItem[];
  input_fields: Record<string, InputFieldMeta>;
  presets: PresetCase[];
  scope_labels: {
    hemodynamic_subtype: Record<string, string>;
    heart_function_stage: Record<string, string>;
    care_setting: Record<string, string>;
    polarity: Record<string, string>;
  };
  graph_scope_stats: Record<string, Record<string, number>>;
  graph_rel_summary: {
    active: number;
    pending: number;
    conditional_polarity: number;
    emergency_isolated: number;
  };
}

interface EvalRuleResult {
  rule_id: string;
  title: string;
  module: string;
  module_label: string;
  category: string;
  severity: string;
  polarity: string;
  grade: string;
  status: 'HIT' | 'NO_MATCH' | 'INSUFFICIENT_DATA' | 'NOT_APPLICABLE';
  summary: string;
  recommended_action: string;
  triggered_factors: string[];
  missing_fields: string[];
  missing_labels: string[];
}

interface EvalResponse {
  counts: {
    HIT: number;
    CRITICAL_ALERTS: number;
    NO_MATCH: number;
    INSUFFICIENT_DATA: number;
    NOT_APPLICABLE: number;
  };
  scd_calculator: null | {
    status: string;
    reason?: string;
    prognostic_index?: number;
    risk_5y_percent: number | null;
    tier: string;
    recommendation?: string;
    caveats?: string[];
    missing_fields: string[];
  };
  results: EvalRuleResult[];
}

const STATUS_TAG: Record<string, { color: string; text: string }> = {
  HIT: { color: 'red', text: '命中触发' },
  NO_MATCH: { color: 'green', text: '未命中' },
  INSUFFICIENT_DATA: { color: 'gold', text: '资料不足' },
  NOT_APPLICABLE: { color: 'default', text: '不适用' },
};

const POLARITY_COLOR: Record<string, string> = {
  CONTRAINDICATED: 'volcano',
  CAUTION: 'orange',
  RECOMMEND: 'blue',
};

const BOOL_OPTIONS = [
  { value: '__missing__', label: '未查 / 未知（三值逻辑缺失）' },
  { value: 'true', label: '是 / 阳性' },
  { value: 'false', label: '否 / 明确阴性' },
];

export default function GoldenRules() {
  const [data, setData] = useState<GoldenOverview | null>(null);
  const [evalRes, setEvalRes] = useState<EvalResponse | null>(null);
  const [evaluating, setEvaluating] = useState(false);
  const [activePreset, setActivePreset] = useState<string>('');
  const [form] = Form.useForm();
  const sequence = useRef(0);
  const clearResult = () => {
    sequence.current++;
    setEvalRes(null);
    setEvaluating(false);
  };

  useEffect(() => {
    request<GoldenOverview>('/golden-rules')
      .then((res) => {
        setData(res);
        if (res.presets.length > 0) {
          applyPreset(res.presets[0], res.input_fields);
        }
      })
      .catch(failure);
  }, []);

  const serializeFormInputs = (
    raw: Record<string, unknown>,
    fieldsMeta: Record<string, InputFieldMeta>,
  ): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    Object.entries(fieldsMeta).forEach(([key, meta]) => {
      const val = raw[key];
      if (val === undefined || val === null || val === '' || val === '__missing__') {
        out[key] = null;
      } else if (meta.type === 'boolean') {
        out[key] = val === true || val === 'true';
      } else if (meta.type === 'number') {
        out[key] = Number(val);
      } else {
        out[key] = String(val);
      }
    });
    return out;
  };

  const applyPreset = (preset: PresetCase, fieldsMeta: Record<string, InputFieldMeta>) => {
    setActivePreset(preset.id);
    const formValues: Record<string, unknown> = {};
    Object.entries(fieldsMeta).forEach(([key, meta]) => {
      const v = preset.inputs[key];
      if (v === undefined || v === null) {
        formValues[key] = meta.type === 'boolean' || meta.type === 'enum' ? '__missing__' : null;
      } else if (meta.type === 'boolean') {
        formValues[key] = v ? 'true' : 'false';
      } else {
        formValues[key] = v;
      }
    });
    form.setFieldsValue(formValues);
    void runEvaluate(serializeFormInputs(formValues, fieldsMeta));
  };

  const review = async (rule: GoldenRuleItem, decision: string) => {
    const reviewer = window.prompt(decision === 'active' ? '确认已逐条核对原文、适用人群及判定逻辑，请填写审核人' : '请填写审核人');
    if (!reviewer?.trim()) return;
    try {
      await request('/golden-rules/' + rule.id + '/review', { decision, reviewer, version: rule.version });
      clearResult();
      setData(await request<GoldenOverview>('/golden-rules'));
    } catch (e) { failure(e); }
  };

  const runEvaluate = async (cleanInputs: Record<string, unknown>) => {
    clearResult();
    const ticket = sequence.current;
    setEvaluating(true);
    try {
      const res = await request<EvalResponse>('/golden-rules/evaluate', { inputs: cleanInputs });
      if (ticket === sequence.current) setEvalRes(res);
    } catch (e) {
      failure(e);
    } finally {
      if (ticket === sequence.current) setEvaluating(false);
    }
  };

  if (!data) {
    return <Card loading style={{ margin: 16 }} />;
  }

  const evalByRule = new Map((evalRes?.results || []).map((r) => [r.rule_id, r]));
  const scd = evalRes?.scd_calculator;

  return (
    <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card
        title={
          <Space wrap>
            <Link to="/rules?disease_code=I42.200">规则中心</Link>
            <span>/</span>
            <Typography.Text strong>肥厚型心肌病（I42.200）15 条黄金临床规则 & SCD 风险计算台</Typography.Text>
            <Tag color="geekblue">人定骨架 · 机器填证据与挂码</Tag>
          </Space>
        }
        extra={
          <Space>
            <Link to="/knowledge-data/graph">查看主库四维图谱</Link>
            <Divider type="vertical" />
            <a href="/hcm-demo.html">Drools 病历试算与规则编写</a>
          </Space>
        }
      >
        <Row gutter={[16, 16]}>
          <Col xs={12} md={6}>
            <Statistic title="主库已生效 HCM 关系边" value={data.graph_rel_summary.active} suffix="条" />
          </Col>
          <Col xs={12} md={6}>
            <Statistic
              title="分亚型消解正反条件对"
              value={data.graph_rel_summary.conditional_polarity}
              suffix="条"
            />
          </Col>
          <Col xs={12} md={6}>
            <Statistic
              title="已隔离负荷试验急救处置"
              value={data.graph_rel_summary.emergency_isolated}
              suffix="条"
            />
          </Col>
          <Col xs={12} md={6}>
            <Statistic title="已发布黄金规则" value={data.rules.filter(r => r.published).length} suffix="/ 15 条" />
          </Col>
        </Row>
        <Divider style={{ margin: '12px 0' }} />
        <Space wrap size={[6, 6]}>
          <Typography.Text type="secondary">主库血流动力学亚型分布：</Typography.Text>
          {Object.entries(data.graph_scope_stats.hemodynamic_subtype || {}).map(([k, cnt]) => (
            <Tag key={k} color="cyan">
              {data.scope_labels.hemodynamic_subtype[k] || k}: {cnt}
            </Tag>
          ))}
          <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
            极性分布：
          </Typography.Text>
          {Object.entries(data.graph_scope_stats.polarity || {}).map(([k, cnt]) => (
            <Tag key={k} color={POLARITY_COLOR[k] || 'default'}>
              {data.scope_labels.polarity[k] || k}: {cnt}
            </Tag>
          ))}
        </Space>
      </Card>

      <Row gutter={[16, 16]}>
        <Col xs={24} xl={9}>
          <Card
            size="small"
            title="结构化患者画像与三值逻辑试算（含 ESC HCM Risk-SCD 公式）"
            extra={
              <Button
                type="primary"
                loading={evaluating}
                onClick={() => void runEvaluate(serializeFormInputs(form.getFieldsValue(), data.input_fields))}
              >
                执行已审核发布的规则
              </Button>
            }
          >
            <Space wrap style={{ marginBottom: 12 }}>
              <Typography.Text type="secondary">典型临床验证病例：</Typography.Text>
              {data.presets.map((p) => (
                <Button
                  key={p.id}
                  size="small"
                  type={activePreset === p.id ? 'primary' : 'default'}
                  onClick={() => applyPreset(p, data.input_fields)}
                >
                  {p.name}
                </Button>
              ))}
            </Space>

            {evalRes && !evalRes.results.length && (
              <Alert type="warning" message="暂无可执行的已发布规则。本次未进行判断，请先审核证据并完成专病发布验证。" />
            )}
            {scd && (
              <Alert
                style={{ marginBottom: 12 }}
                type={
                  scd.tier === 'HIGH_RISK_GE_6' || scd.tier === 'SECONDARY_PREVENTION_CLASS_I'
                    ? 'error'
                    : scd.tier === 'INTERMEDIATE_4_TO_6'
                      ? 'warning'
                      : 'info'
                }
                showIcon
                message={
                  scd.risk_5y_percent !== null
                    ? `ESC HCM Risk-SCD 5 年猝死预测风险：${scd.risk_5y_percent}%（PI = ${scd.prognostic_index}）`
                    : `ESC HCM Risk-SCD 状态：${scd.tier}`
                }
                description={scd.recommendation || scd.reason}
              />
            )}

            <Form
              form={form}
              onValuesChange={clearResult}
              layout="vertical"
              size="small"
              style={{ maxHeight: 620, overflowY: 'auto', paddingRight: 6 }}
            >
              <Row gutter={8}>
                {Object.entries(data.input_fields).map(([key, meta]) => (
                  <Col span={12} key={key}>
                    <Form.Item
                      name={key}
                      label={
                        <span>
                          {meta.label}
                          {meta.unit ? ` (${meta.unit})` : ''}
                        </span>
                      }
                    >
                      {meta.type === 'number' ? (
                        <InputNumber style={{ width: '100%' }} placeholder="留空=资料不足" />
                      ) : meta.type === 'boolean' ? (
                        <Select options={BOOL_OPTIONS} />
                      ) : (
                        <Select
                          options={[
                            { value: '__missing__', label: '未查 / 未知' },
                            ...(meta.options || []).map((opt) => ({ value: opt, label: opt })),
                          ]}
                        />
                      )}
                    </Form.Item>
                  </Col>
                ))}
              </Row>
            </Form>
          </Card>
        </Col>

        <Col xs={24} xl={15}>
          <Card
            size="small"
            title="HCM 15 条黄金临床规则实时判定与指南溯源明细"
            extra={
              evalRes && (
                <Space>
                  <Tag color="red">命中 {evalRes.counts.HIT}</Tag>
                  <Tag color="volcano">高危红线 {evalRes.counts.CRITICAL_ALERTS}</Tag>
                  <Tag color="gold">资料不足 {evalRes.counts.INSUFFICIENT_DATA}</Tag>
                  <Tag color="green">未命中 {evalRes.counts.NO_MATCH}</Tag>
                  <Tag>不适用 {evalRes.counts.NOT_APPLICABLE}</Tag>
                </Space>
              )
            }
          >
            <Table
              rowKey="id"
              size="small"
              pagination={false}
              dataSource={data.rules}
              expandable={{
                expandedRowRender: (rule) => {
                  const res = evalByRule.get(rule.id);
                  return (
                    <Descriptions size="small" column={1} bordered>
                      <Descriptions.Item label="审核与发布">
                        <Space>
                          版本 {rule.version.slice(0, 10)}
                          <Button disabled={!!rule.blockers.length || !rule.bound_edges.length || rule.status === 'active'} onClick={() => void review(rule, 'active')}>审核通过</Button>
                          <Button danger onClick={() => void review(rule, 'rejected')}>拒绝 / 停用</Button>
                          通过后需在专病发布批次完成验证
                        </Space>
                      </Descriptions.Item>
                      <Descriptions.Item label="逐项证据核对">
                        {rule.blockers.length > 0 && <Alert type="warning" message={rule.blockers.join(' · ')} />}
                        {rule.claims.map(claim => (
                          <div key={claim.name} style={{marginTop: 10}}>
                            <Tag color={claim.passed ? 'green' : 'orange'}>{claim.name}</Tag>
                            {claim.candidates.map(edge => (
                              <details key={edge.edge_id}>
                                <summary>{edge.target} · {edge.reason} · {edge.doc_id} 第{edge.page ?? '?'}页</summary>
                                {edge.quote}（{edge.edge_id}）
                              </details>
                            ))}
                            {!claim.candidates.length && (claim.passages.length ? '原文有线索，缺少对应图谱关系' : '当前文档未检出对应原文')}
                            {claim.passages.map((p, i) => (
                              <details key={i}>
                                <summary>{p.doc_id} 第{p.page ?? '?'}页 · {p.eligible ? '原文检索线索' : '版面待复核'}</summary>
                                {p.excerpt}
                              </details>
                            ))}
                          </div>
                        ))}
                      </Descriptions.Item>
                      <Descriptions.Item label="临床判定逻辑">{rule.logic_summary}</Descriptions.Item>
                      <Descriptions.Item label="专科处置建议">{rule.action}</Descriptions.Item>
                      {res && (
                        <Descriptions.Item label="本次试算轨迹">
                          <div>{res.summary}</div>
                          {res.missing_labels.length > 0 && (
                            <div style={{ marginTop: 4 }}>
                              <Tag color="gold">待补查指标</Tag>
                              {res.missing_labels.join('、')}
                            </div>
                          )}
                        </Descriptions.Item>
                      )}
                      <Descriptions.Item label="已绑定院内字典码">
                        {rule.bound_codes.length ? (
                          <Space wrap>
                            {rule.bound_codes.map((c) => (
                              <Tag key={c.code + c.term} color="green">
                                {c.term} · {c.code}
                              </Tag>
                            ))}
                          </Space>
                        ) : (
                          '按结构化指标字段映射'
                        )}
                      </Descriptions.Item>
                      <Descriptions.Item label="关联主库图谱边与指南原句">
                        {rule.bound_edges.length > 0 && (
                          <div style={{ marginBottom: 6 }}>
                            {rule.bound_edges.map((e) => (
                              <Tag key={e.edge_id} color={e.status === 'active' ? 'geekblue' : 'default'}>
                                {e.relation_type} → {e.target} ({e.status})
                              </Tag>
                            ))}
                          </div>
                        )}
                        {rule.bound_quotes.map((q, idx) => (
                          <div key={idx} style={{ fontSize: 12, color: '#555', marginBottom: 4 }}>
                            [{q.doc_id} P{q.page_no ?? '?'}] “{q.quote}”
                          </div>
                        ))}
                      </Descriptions.Item>
                    </Descriptions>
                  );
                },
              }}
              columns={[
                {
                  title: '编号 / 模块',
                  width: 145,
                  render: (_, r) => (
                    <>
                      <Typography.Text strong>{r.id}</Typography.Text>
                      <br />
                      <Tag>{r.module_label}</Tag>
                      <Tag>{r.published ? '已发布' : r.status === 'active' ? '待发布' : r.status === 'rejected' ? '已停用' : '待审核'}</Tag>
                    </>
                  ),
                },
                {
                  title: '黄金规则与四维临床作用域',
                  render: (_, r) => (
                    <>
                      <div>
                        <Badge
                          status={r.severity === 'CRITICAL' ? 'error' : r.severity === 'HIGH' ? 'warning' : 'processing'}
                        />
                        <Typography.Text strong>{r.title}</Typography.Text>{' '}
                        {r.grade && <Tag color="purple">{r.grade}</Tag>}
                      </div>
                      <Space wrap size={4} style={{ marginTop: 4 }}>
                        <Tag color="cyan">
                          {data.scope_labels.hemodynamic_subtype[r.hemodynamic_subtype] || r.hemodynamic_subtype}
                        </Tag>
                        <Tag>
                          {data.scope_labels.heart_function_stage[r.heart_function_stage] || r.heart_function_stage}
                        </Tag>
                        <Tag color={POLARITY_COLOR[r.polarity] || 'default'}>
                          {data.scope_labels.polarity[r.polarity] || r.polarity}
                        </Tag>
                      </Space>
                    </>
                  ),
                },
                {
                  title: '试算结果',
                  width: 240,
                  render: (_, r) => {
                    const res = evalByRule.get(r.id);
                    if (!res) return <Tag>{r.published ? "待试算" : "不参与试算"}</Tag>;
                    const meta = STATUS_TAG[res.status] || { color: 'default', text: res.status };
                    return (
                      <div>
                        <Tag color={meta.color}>{meta.text}</Tag>
                        <div style={{ fontSize: 12, marginTop: 4 }}>{res.summary}</div>
                      </div>
                    );
                  },
                },
              ]}
            />
          </Card>
        </Col>
      </Row>
    </div>
  );
}
