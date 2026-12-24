import Triples, { Attributes } from './Triples';
import { Models, Dictionary, CodingTag, type RuleProfile, type Extension, type Coding } from './Profiles';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert, Button, Card, Select, Space, Table, Tabs, Tag, message } from 'antd';
import { request, download, failure, shortTime, type Batch, type Topic } from './client';

type Dict = Record<string, string>;
type Options = { layers: Record<string, string[]>; targets: Dict; categories: Dict };
export type Projection = {
  version: string;
  stale?: boolean;
  batch: Batch;
  facts: Record<
    string,
    {
      fields: Dict;
      coding: Coding;
      extension: Dict;
      codedName: string;
      model: string;
      name: string;
      scenario: string;
      relation: string;
      node: string;
      topic: string;
      bindings: string[];
      candidates: string[];
      properties: Dict;
      issues: string[];
      eligible: boolean;
    }
  >;
  rules: Record<
    string,
    {
      sourceCategory: string;
      action: string;
      templateErrors: string[];
      condition_json: {
        leaves: {
          role: string;
          lab_code: string | null;
          lab_name: string;
          coding: Coding['match'];
          judgment: Dict;
        }[];
      };
      rule_category: string;
      scenario: string;
      statement: string;
      issues: string[];
      passed: number;
      total: number;
      eligible: boolean;
    }
  >;
};
type Impact = { facts: string[]; rules: string[] };
export type Report = Projection & {
  saved: boolean;
  specs: Record<string, Topic>;
  layers: Record<string, string[]>;
  extensions: string[];
  options: Options;
  registry: {
    relations: Record<string, { relationName: string; rel_properties?: { name?: string; code: string }[] }>;
    profiles: Record<string, RuleProfile>;
    extensionModels: Record<string, Extension>;
    models: Record<string, { name: string; fields: string[] }>;
    categories: Record<string, { display_name: string }>;
  };
  history: {
    run: string;
    modified: string;
    version: string;
    impact: Impact;
    options: Options;
    batch: string;
  }[];
  impact: Impact;
  graph: {
    nodes: {
      properties: Dict;
      id: string;
      label: string;
      kind: string;
      bindings: string[];
      coding: Coding;
    }[];
    edges: { source: string; target: string; relation: string; evidence: string; properties?: Dict }[];
  };
  ruleTemplates: string[][];
};
const badge = (x: string) => (
  <Tag key={x} color={x.startsWith('ext.') ? 'orange' : 'blue'}>
    {x}
  </Tag>
);
export default function Mapping() {
  const [report, update] = useState<Report>(),
    [draft, set] = useState<Options>(),
    [token, base] = useState(''),
    [busy, wait] = useState(false),
    [dirty, mark] = useState(false);
  async function run(mode: 'read' | 'preview' | 'save') {
    wait(true);
    try {
      const r = await request<Report>(
        '/mapping',
        mode === 'read' ? undefined : { ...draft, version: token, simulate_release: mode === 'save' },
        mode === 'save',
      );
      update(r);
      set(r.options);
      mark(false);
      if (mode !== 'preview') base(r.version);
      if (mode === 'save') message.success('转换已保存，模拟回执已验证');
    } catch (e) {
      failure(e);
    } finally {
      wait(false);
    }
  }
  useEffect(() => {
    void run('read');
  }, []);
  if (!report || !draft)
    return (
      <Card loading={busy}>
        <Button onClick={() => run('read')}>重新读取模板</Button>
      </Card>
    );
  const r = report,
    models = r.registry.models,
    facts = Object.entries(r.facts).map(([id, x]) => ({ id, ...x })),
    rules = Object.entries(r.rules).map(([id, x]) => ({ id, ...x }));
  function edit(o: Options) {
    set(o);
    mark(true);
  }
  const pick = (kind: 'targets' | 'categories', key: string, options: { value: string; label: string }[]) => (
    <Select
      disabled={busy}
      style={{ width: 225 }}
      showSearch
      optionFilterProp="label"
      value={draft[kind][key]}
      options={options}
      onChange={(v) => edit({ ...draft, [kind]: { ...draft[kind], [key]: v } })}
    />
  );
  const targets = [
    ...Object.entries(models).map(([value, m]) => ({ value, label: m.name + ' · ' + value })),
    ...r.extensions.map((value) => ({
      value,
      label:
        r.specs[r.registry.extensionModels[value].topic].layer +
        ' · ' +
        r.registry.extensionModels[value].name +
        '（预研）',
    })),
  ];
  const issues = (a: string[]) =>
    a.length ? (
      a.map((x) => (
        <Tag color="gold" key={x}>
          {x}
        </Tag>
      ))
    ) : (
      <Tag color="green">结构匹配</Tag>
    );
  const inherited = (
    <>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit,minmax(235px,1fr))',
          gap: 12,
          marginBottom: 16,
        }}
      >
        {Object.entries(r.layers).map(([layer, fields], i) => (
          <Card
            key={layer}
            size="small"
            title={['01　通用实体类型', '02　心血管专科', '03　肥厚型心肌病'][i]}
          >
            <div style={{ minHeight: 60 }}>{fields.map(badge)}</div>
            <Select
              mode="tags"
              disabled={busy}
              placeholder="增加本层字段，回车确认"
              style={{ width: '100%' }}
              value={draft.layers[layer]}
              onChange={(v) => edit({ ...draft, layers: { ...draft.layers, [layer]: v } })}
            />
          </Card>
        ))}
      </div>
      <p>
        下层继承上层字段。默认实体类型允许按概念细分，手动改选将覆盖场景内的细分映射并转入待审。展开查看有效字段。
      </p>
      <Table
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={Object.values(r.specs)}
        expandable={{
          expandedRowRender: (t) => (
            <>
              <p>
                {t.question}　<Link to={'/hcm-lab?page=template&topic=' + t.id}>编辑问题与检索词</Link>
              </p>
              {t.fields.map(badge)}
              <p>
                目标实体类型属性　
                {models[draft.targets[t.id]]?.fields.join('、') ||
                  r.registry.extensionModels[draft.targets[t.id]]?.statementFields.join('、') ||
                  '预研扩展，仅在本地保存'}
              </p>
            </>
          ),
        }}
        columns={[
          { title: '抽取场景', dataIndex: 'name' },
          { title: '所属层', dataIndex: 'layer' },
          {
            title: '默认目标实体类型',
            render: (_, t) =>
              pick(
                'targets',
                t.id,
                targets.filter((o) => {
                  const ext = r.registry.extensionModels[o.value];
                  const levels = Object.keys(r.layers);
                  return !ext || levels.indexOf(r.specs[ext.topic].layer) <= levels.indexOf(t.layer);
                }),
              ),
          },
          {
            title: '实际目标实体类型',
            render: (_, t) =>
              [...new Set(facts.filter((f) => f.topic === t.id).map((f) => f.model))].map(badge),
          },
          {
            title: '陈述 / 规则',
            render: (_, t) =>
              facts.filter((f) => f.topic === t.id).length +
              ' / ' +
              rules.filter((x) => r.facts[x.statement].topic === t.id).length,
          },
        ]}
      />
    </>
  );
  const converted = (
    <Table
      size="small"
      rowKey="id"
      dataSource={facts}
      expandable={{
        expandedRowRender: (f) => (
          <>
            <p>
              挂码对象　{f.codedName}　<CodingTag coding={f.coding} />
            </p>
            <Attributes values={{ ...f.properties, ...f.extension }} />
            <p>
              绑定字典　{f.bindings.join('、') || '无'}　候选编码　{f.candidates.join('、') || '无'}
            </p>
            <Link to={'/knowledge-data/graph?source=hcm-research&statement=' + f.id}>
              查看已保存图谱与原文
            </Link>
          </>
        ),
      }}
      columns={[
        {
          title: '概念 / 场景',
          render: (_, f) => (
            <>
              {f.name}
              <br />
              {f.scenario}
            </>
          ),
        },
        {
          title: '实体类型 / 关系',
          render: (_, f) => (
            <>
              {badge(f.model)}
              <br />
              {f.relation}
            </>
          ),
        },
        {
          title: '校验结果',
          render: (_, f) => issues(f.issues),
          filters: [...new Set(facts.flatMap((f) => f.issues))].map((value) => ({ value, text: value })),
          onFilter: (v, f) => f.issues.includes(String(v)),
        },
        { title: '模拟', render: (_, f) => (f.eligible ? '可演练' : '暂缓') },
      ]}
    />
  );
  const cats = new Map(r.ruleTemplates.map(([id, n]) => [id, n]));
  Object.entries(r.registry.categories).forEach(([id, x]) => cats.set(id, x.display_name));
  const categories = (
    <Table
      size="small"
      rowKey={(x) => x[0]}
      pagination={false}
      dataSource={r.ruleTemplates}
      columns={[
        { title: '规则模板', render: (_, x) => x[1] },
        {
          title: '类别映射',
          render: (_, x) =>
            pick(
              'categories',
              x[0],
              Array.from(cats, ([value, label]) => ({ value, label: label + ' · ' + value })),
            ),
        },
        {
          title: '正式配置',
          render: (_, x) => r.registry.categories[draft.categories[x[0]]]?.display_name || '仅预研',
        },
        {
          title: '已转换规则与回放',
          render: (_, x) =>
            rules
              .filter((v) => v.sourceCategory === x[0])
              .map((v) => (
                <div key={v.id}>
                  <Link to={'/rules?source=hcm-research&statement=' + v.statement}>{v.scenario}</Link>　
                  {v.passed}/{v.total}
                </div>
              )),
        },
      ]}
    />
  );
  const history = (
    <>
      <Alert
        type="info"
        title={
          '当前对比上次保存影响 ' + r.impact.facts.length + ' 条陈述、' + r.impact.rules.length + ' 条规则'
        }
        description={[
          ...r.impact.facts.map((k) => r.facts[k]?.scenario || k),
          ...r.impact.rules.map((k) => r.rules[k]?.scenario || k),
        ].join('、')}
      />
      {r.history.map((h) => (
        <Card
          key={h.run}
          size="small"
          title={shortTime(h.modified) + ' · ' + h.version.slice(0, 12)}
          extra={
            <Button disabled={busy} onClick={() => edit(h.options)}>
              载入配置草案
            </Button>
          }
        >
          {h.batch}　变更 {h.impact.facts.length} 条陈述 / {h.impact.rules.length} 条规则
        </Card>
      ))}
    </>
  );
  const cdss = (
    <>
      <Alert
        type="warning"
        title="仅模拟图谱和规则装载，不连接正式 CDSS"
        description="正式图谱需核准实体编码和关系。规则需绑定指标、依据标准、适用人群并验证引擎支持。所有条目仍需人工审核。"
      />
      {r.saved && (
        <p>
          {r.batch.id} · {r.batch.status} · {Object.keys(r.batch.receipts).length} 项本地回执
        </p>
      )}
      <Table
        size="small"
        rowKey="id"
        dataSource={rules}
        columns={[
          { title: '场景', dataIndex: 'scenario' },
          { title: '规则类别', dataIndex: 'rule_category' },
          { title: '正式接口缺口', render: (_, v) => issues(v.issues) },
          { title: '回放', render: (_, v) => v.passed + '/' + v.total },
          { title: '模拟', render: (_, v) => (v.eligible ? '可演练' : '暂缓') },
        ]}
      />
    </>
  );
  return (
    <Card
      title={
        <Space wrap>
          <Link to="/templates/graph?schema=disease">疾病图谱分层管理</Link> / 心血管 / 肥厚型心肌病
          <Tag color="orange">预研数据</Tag>
        </Space>
      }
    >
      <Space wrap>
        <Button onClick={() => run('read')} disabled={busy}>
          重新加载
        </Button>
        <Button loading={busy} onClick={() => run('preview')}>
          预览转换与影响
        </Button>
        <Button type="primary" loading={busy} disabled={dirty || r.saved} onClick={() => run('save')}>
          保存版本并模拟发布
        </Button>
        <Button onClick={() => download('HCM-映射转换', r)}>导出转换报告</Button>
        <Link to="/hcm-lab?page=template">专病抽取配置</Link>
        <Link to="/knowledge-data/graph?source=hcm-research">预研图谱</Link>
        <Link to="/rules?source=hcm-research">预研规则</Link>
        <Link to="/rules/hcm-templates">扩展规则模板</Link>
      </Space>
      <p>
        {dirty
          ? '草案已变化，请先预览。下方统计为上次计算结果。'
          : r.saved
            ? '已保存 · ' + r.version.slice(0, 12)
            : '转换预览 · 尚未保存'}
        {' · '}
        {Object.keys(models).length} 个通用实体类型可选　{facts.filter((f) => models[f.model]).length}/
        {facts.length} 条陈述复用现有实体类型　{r.graph.nodes.length} 实体 / {r.graph.edges.length}{' '}
        条带来源关系
        {' · '}
        {rules.length} 条规则
      </p>
      <Tabs
        items={[
          { key: 'layers', label: '三元组与属性', children: <Triples r={r} controls={inherited} /> },
          { key: 'models', label: '专病实体类型', children: <Models data={r} /> },
          { key: 'dictionary', label: '字典挂码', children: <Dictionary data={r} /> },
          { key: 'facts', label: '实体与关系校验', children: converted },
          { key: 'rules', label: '规则模板映射', children: categories },
          { key: 'impact', label: '版本与影响', children: history },
          { key: 'cdss', label: 'CDSS 能力与模拟', children: cdss },
        ]}
      />
    </Card>
  );
}
