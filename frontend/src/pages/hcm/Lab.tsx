import type { Report } from './Mapping';
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  Alert,
  Button,
  Empty,
  Form,
  Input,
  Progress,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  message,
} from 'antd';
import { ArrowRightOutlined, DownloadOutlined, ExperimentOutlined, ReloadOutlined } from '@ant-design/icons';
import { coverage, download, failure, request, shortTime, type Context, type Workspace } from './client';
import { Sources, Fusion } from './Sources';
import { Rules } from './Rules';
import { Releases } from './Releases';
import './lab.css';

const sections = [
  ['template', '专病模板', 'P0'],
  ['sources', '来源与抽取', 'P0'],
  ['fusion', '多指南融合', 'P0'],
  ['rules', '规则试算', 'P1'],
  ['coverage', '完整性评估', 'P1'],
  ['publish', 'CDSS 发布演练', 'P0'],
];

export default function Lab() {
  const [params, set] = useSearchParams();
  const [ws, setWs] = useState<Workspace>();
  const [loading, setLoading] = useState(true);
  const refresh = async () => {
    setLoading(true);
    try {
      setWs(await request<Workspace>(''));
    } catch (e) {
      failure(e);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void refresh();
  }, []);
  if (!ws)
    return (
      <div className="hcm-lab">{loading ? <Spin /> : <Button onClick={refresh}>重新载入工作台</Button>}</div>
    );
  const topic =
    ws.topics.find((t) => t.id === params.get('topic')) || ws.topics.find((t) => t.id === 'diagnosis')!;
  const page = sections.find((s) => s[0] === params.get('page'))?.[0] || 'template';
  const go = (p: string, t = topic.id, category?: string) =>
    set({ page: p, topic: t, ...(category ? { category } : {}) });
  const ctx = { ws, refresh, topic, go };
  const stats = ws.topics.map((t) => coverage(ws, t));
  const count = stats.filter((s) => s.accepted).length;
  return (
    <div className="hcm-lab">
      <header>
        <div>
          <div className="lab-eyebrow">
            <ExperimentOutlined /> 技术预研　/　心血管专科　/　HCM
          </div>
          <h1>
            肥厚型心肌病 <span>专病知识工作台</span>
          </h1>
          <p>独立保存预研记录。仅用于功能验证，不写入正式图谱、规则或 CDSS。</p>
        </div>
        <Space wrap>
          <Link to="/templates/graph?schema=disease">疾病图谱分层管理</Link>
          <Link to="/templates/graph/hcm">三元组实例与转换</Link>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={refresh}>
            刷新
          </Button>
          <Button
            icon={<DownloadOutlined />}
            onClick={() =>
              download('HCM-预研交接', {
                ...ws,
                environment: 'LOCAL_SIMULATION',
                exportedAt: new Date().toISOString(),
              })
            }
          >
            导出交接数据
          </Button>
        </Space>
      </header>
      <div className="lab-stats">
        {[
          ['已采纳问题', count + ' / ' + stats.length, 'coverage'],
          ['原文陈述', ws.statements.length, 'fusion'],
          ['待裁决问题', stats.filter((s) => s.conflict).length, 'fusion'],
          ['可试算草案', ws.drafts.filter((d) => d.ready).length, 'rules'],
          ['本地演练批次', ws.batches.length, 'publish'],
        ].map(([name, n, p]) => (
          <button key={name} onClick={() => go(String(p))}>
            <span>{name}</span>
            <strong>{n}</strong>
          </button>
        ))}
      </div>
      <Tabs
        activeKey={page}
        onChange={(p) => go(p)}
        items={sections.map(([key, label, level]) => ({
          key,
          label: (
            <>
              {label} <small>{level}</small>
            </>
          ),
        }))}
      />
      {!['publish', 'coverage'].includes(page) && (
        <div className="lab-tools">
          <span>临床场景</span>
          <Select
            value={topic.id}
            style={{ minWidth: 190 }}
            onChange={(v) => go(page, v)}
            options={ws.topics.map((t, i) => ({
              value: t.id,
              label: (i + 1).toString().padStart(2, '0') + '　' + t.name,
            }))}
          />
          <strong>{topic.question}</strong>
        </div>
      )}
      <div key={topic.id + page + params.get('category')}>
        {page === 'template' ? (
          <Template {...ctx} />
        ) : page === 'sources' ? (
          <Sources {...ctx} />
        ) : page === 'fusion' ? (
          <Fusion {...ctx} />
        ) : page === 'rules' ? (
          <Rules {...ctx} />
        ) : page === 'coverage' ? (
          <Coverage {...ctx} />
        ) : (
          <Releases {...ctx} />
        )}
      </div>
    </div>
  );
}

function Template({ ws, topic, go, refresh }: Context) {
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<Report>();
  useEffect(() => {
    request<Report>('/mapping')
      .then(setReport)
      .catch((err) => failure(err));
  }, []);
  const examples = report?.graph.edges
    .filter((e) => report.facts[e.evidence]?.topic === topic.id)
    .sort(
      (a, b) =>
        Number(a.relation === 'HAS_CLINICAL_GUIDELINES') - Number(b.relation === 'HAS_CLINICAL_GUIDELINES'),
    )
    .slice(0, 2);
  const entity = (id: string) => report?.graph.nodes.find((n) => n.id === id)?.label || id;
  return (
    <div className="lab-grid">
      <section>
        <h2>三元组抽取配置</h2>
        <Link to="/templates/graph/hcm">查看起始实体 → 关系 → 目标实体及属性</Link>
        <p>上层字段自动传给下层。点选临床场景可编辑检索词及扩展字段。</p>
        {Object.entries(ws.layers).map(([layer, fields], i) => (
          <div className="lab-level" key={layer}>
            <h3>
              <b>0{i + 1}</b> {layer}模板
            </h3>
            <p>{fields.join(' · ')}</p>
            <Space wrap size={6}>
              {ws.topics
                .filter((t) => t.layer === layer)
                .map((t) => (
                  <Button
                    type={topic.id === t.id ? 'primary' : 'default'}
                    key={t.id}
                    onClick={() => go('template', t.id)}
                  >
                    {t.name}
                  </Button>
                ))}
            </Space>
          </div>
        ))}
      </section>
      <section>
        <div className="lab-row">
          <h2>{topic.name}</h2>
          <Tag color="cyan">{topic.entity}</Tag>
        </div>
        {report && (
          <>
            <b>预研三元组示例</b>
            {examples?.length ? (
              examples.map((e) => (
                <p key={e.evidence + e.relation}>
                  {entity(e.source)} → {report.registry.relations[e.relation]?.relationName || e.relation} →{' '}
                  {entity(e.target)}
                </p>
              ))
            ) : (
              <p>当前场景暂无实例</p>
            )}
          </>
        )}
        <p>
          {topic.modified ? '本地修订于 ' + shortTime(topic.modified) : '内置 v1'} ·
          仅影响后续预研抽取，已有陈述保留原问题。
        </p>
        <Form
          layout="vertical"
          initialValues={{ question: topic.question, terms: topic.terms, extra: topic.extra || [] }}
          onFinish={async (v) => {
            setBusy(true);
            try {
              await request('/topics/' + topic.id, v, true);
              await refresh();
              message.success('预研模板已保存');
            } catch (e) {
              failure(e);
            } finally {
              setBusy(false);
            }
          }}
        >
          <Form.Item label="临床问题" name="question" rules={[{ required: true }]}>
            <Input.TextArea maxLength={200} rows={2} />
          </Form.Item>
          <Form.Item label="本地检索词 · 输入后回车" name="terms" rules={[{ required: true }]}>
            <Select mode="tags" tokenSeparators={['，', ',']} />
          </Form.Item>
          <Form.Item label="新增字段 · 输入后回车" name="extra">
            <Select mode="tags" tokenSeparators={['，', ',']} />
          </Form.Item>
          <h3>当前有效字段</h3>
          <Space wrap size={4}>
            {topic.fields.map((f) => (
              <Tag key={f}>{f}</Tag>
            ))}
          </Space>
          <div className="lab-actions">
            <Button loading={busy} htmlType="submit">
              保存模板
            </Button>
            <Button type="primary" onClick={() => go('sources')}>
              查找证据 <ArrowRightOutlined />
            </Button>
          </div>
        </Form>
      </section>
    </div>
  );
}

function Coverage({ ws, go }: Context) {
  const data = ws.topics.map((t) => ({ ...t, ...coverage(ws, t) }));
  const metrics = [
    ['有原文陈述', data.filter((r) => r.sources).length],
    ['多来源对照', data.filter((r) => r.sources >= 2).length],
    ['已有采纳', data.filter((r) => r.accepted).length],
    ['关联可试算草案', data.filter((r) => r.n).length],
  ] as const;
  return (
    <section>
      <div className="lab-row">
        <h2>知识覆盖与缺口</h2>
        <Button onClick={() => download('HCM-覆盖缺口', data)}>导出问题清单</Button>
      </div>
      <p>
        按 {data.length}{' '}
        个问题去重统计。仅计入本预研空间的陈述，相同篇名合并计数。既有图谱不自动算作已审核答案。
      </p>
      <div className="lab-meters">
        {metrics.map(([label, n]) => (
          <div key={label}>
            <b>
              {label}　{n}/{data.length}
            </b>
            <Progress percent={Math.round((n * 100) / data.length)} />
          </div>
        ))}
      </div>
      <Alert
        type="info"
        showIcon
        title="真实 CDSS 可表达率、运行回执及病例一致性尚未评估。模拟结果不参与临床验收。"
      />
      <Table
        rowKey="id"
        dataSource={data}
        size="small"
        pagination={false}
        scroll={{ x: 710 }}
        columns={[
          { title: '知识模块', dataIndex: 'name' },
          { title: '问题', dataIndex: 'question', width: '38%' },
          { title: '来源', dataIndex: 'sources' },
          { title: '采纳', dataIndex: 'accepted' },
          { title: '草案', dataIndex: 'n' },
          {
            title: '状态',
            render: (_, r) => (
              <Tag color={r.conflict ? 'orange' : r.accepted ? 'green' : 'default'}>{r.status}</Tag>
            ),
          },
          {
            title: '下一步',
            render: (_, r) => (
              <Button
                type="link"
                onClick={() =>
                  go(
                    r.conflict || (!r.accepted && r.sources) ? 'fusion' : r.accepted ? 'rules' : 'sources',
                    r.id,
                  )
                }
              >
                {r.conflict || (!r.accepted && r.sources) ? '对照审核' : r.accepted ? '规则试算' : '补充证据'}
              </Button>
            ),
          },
        ]}
      />
    </section>
  );
}

export function Start({ text, click }: { text: string; click: () => void }) {
  return (
    <Empty description={text}>
      <Button onClick={click}>查找证据</Button>　<Link to="/documents">文档管理</Link>
    </Empty>
  );
}
