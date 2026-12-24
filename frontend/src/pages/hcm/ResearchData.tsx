import { CodingTag } from './Profiles';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Alert, Button, Card, Drawer, Input, Select, Space, Table, Tag } from 'antd';
import * as echarts from 'echarts';
import type { Projection } from './Mapping';
import { request, type Batch, type Draft, type Statement, type Topic } from './client';

type Fact = Statement & { included: boolean; pdf?: { url: string }; web: { note: string }[] };
type Snapshot = {
  mapping?: Projection & { graph: Snapshot['graph'] };
  statements: Fact[];
  rules: Draft[];
  topics: Record<string, Topic>;
  categories: string[][];
  batch: Batch & { environment: string };
  graph: {
    nodes: { id: string; label: string; kind: string }[];
    edges: { source: string; target: string; relation: string; evidence: string | null }[];
  };
  tests: Record<
    string,
    { case: string; result: string; inputs: Record<string, { value: string; unit: string }> }[]
  >;
};
function Network({ data, facts, select }: { data: Snapshot; facts: Fact[]; select: (s: Fact) => void }) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const chart = echarts.init(el.current!);
    const ids = new Set(facts.map((s) => s.id));
    const graph = data.graph;
    const edges = graph.edges.filter((e) => e.evidence && ids.has(e.evidence));
    const visible = new Set(edges.flatMap((e) => [e.source, e.target]));
    edges.push(...graph.edges.filter((e) => !e.evidence && (visible.has(e.source) || visible.has(e.target))));
    const nodes = graph.nodes.filter((n) => edges.some((e) => e.source === n.id || e.target === n.id));
    const kinds = [...new Set(nodes.map((n) => n.kind))];
    const compact = nodes.length > 50;
    chart.setOption({
      animation: false,
      legend: { bottom: 0, itemWidth: 10, itemHeight: 10 },
      tooltip: { renderMode: 'richText' },
      series: [
        {
          type: 'graph',
          layout: 'force',
          roam: true,
          draggable: true,
          force: {
            repulsion: compact ? 95 : 480,
            edgeLength: compact ? 36 : 86,
            gravity: 0.16,
            friction: 0.55,
          },
          categories: kinds.map((name) => ({ name })),
          data: nodes.map((n) => ({
            id: n.id,
            name: n.label,
            category: kinds.indexOf(n.kind),
            symbolSize: n.id === 'HCM' ? 40 : n.kind === '主题' ? 28 : compact ? 11 : 19,
            label: {
              show: compact
                ? ['疾病', '主题', 'Disease'].includes(n.kind)
                : !['原文切片', '联网对照'].includes(n.kind),
              formatter:
                n.kind === '陈述'
                  ? facts.find((s) => s.id === n.id)?.scenario
                  : n.kind === '模拟规则'
                    ? '规则 · ' + n.label
                    : n.label,
              position: 'bottom',
              width: 130,
              overflow: 'truncate',
              backgroundColor: '#ffffffdd',
              padding: 2,
            },
          })),
          links: edges.map((e) => ({ ...e, value: e.relation })),
          edgeSymbol: ['none', 'arrow'],
          edgeSymbolSize: 5,
          emphasis: { focus: 'adjacency', label: { show: true } },
          lineStyle: { color: 'source', opacity: 0.55 },
        },
      ],
    });
    chart.on('click', (p) => {
      const obj = p.data as { id?: string; evidence?: string };
      const id =
        obj.evidence ||
        edges.find((e) => e.evidence && (e.target === obj.id || e.source === obj.id))?.evidence;
      const s = facts.find((v) => v.id === id);
      if (s) select(s);
    });
    const watcher = new ResizeObserver(() => chart.resize());
    watcher.observe(el.current!);
    return () => {
      watcher.disconnect();
      chart.dispose();
    };
  }, [facts, data, select]);
  return <div ref={el} style={{ height: '52vh', minHeight: 390, background: '#f8fbfd' }} />;
}
export default function ResearchData({ mode }: { mode: 'rules' | 'graph' }) {
  const [data, set] = useState<Snapshot>();
  const [error, fail] = useState(false);
  const [params] = useSearchParams();
  const [filter, choose] = useState('');
  const [query, search] = useState('');
  const [selected, select] = useState<Fact>();
  const [receipt, show] = useState<Batch>();
  const [mapped, toggle] = useState(true);
  const graph = mode === 'graph';
  useEffect(() => {
    let live = true;
    request<Snapshot>('/mapped-snapshot')
      .then((x: Snapshot) => {
        if (x.batch.environment !== 'LOCAL_SIMULATION' || x.batch.mode !== 'research') throw Error();
        if (live) set(x);
      })
      .catch(() => {
        if (live) fail(true);
      });
    return () => {
      live = false;
    };
  }, []);
  useEffect(() => {
    select(data?.statements.find((s) => s.id === params.get('statement')));
  }, [data, params]);
  if (error) return <Alert type="warning" title="未找到本地 HCM 预研快照，请检查数据目录和映射版本" />;
  if (!data) return <Card loading />;
  const mp = mapped ? data.mapping : undefined;
  const { statements, rules, topics, tests } = data;
  const batch = mp?.batch || data.batch;
  const view = mp ? { ...data, graph: mp.graph } : data;
  const rule = (s: Fact) => rules.find((r) => r.statement === s.id);
  const category = (r: Draft) => data.categories.find((x) => x[0] === r.category)?.[1];
  const rows = statements.filter((s) => {
    const r = rule(s);
    return (
      (graph || r) &&
      (!filter || (graph ? s.topic : r?.category) === filter) &&
      [
        s.claim,
        s.population,
        s.scenario,
        s.attributes['标准概念'],
        r?.action,
        r && category(r),
        topics[s.topic].name,
      ]
        .join(' ')
        .toLowerCase()
        .includes(query.trim().toLowerCase())
    );
  });
  const draft = selected && rule(selected);
  const link = (s: Fact) => (
    <Link to={(graph ? '/rules' : '/knowledge-data/graph') + '?source=hcm-research&statement=' + s.id}>
      {graph ? '关联规则' : '图谱依据'}
    </Link>
  );
  return (
    <Card
      title={'肥厚型心肌病 · ' + (graph ? '知识图谱' : '规则中心')}
      extra={
        <Space wrap>
          <Tag color="cyan">预研数据</Tag>
          {!graph && <Link to="/rules/hcm-templates">扩展规则模板</Link>}
          <Button
            onClick={() =>
              mp
                ? show(batch)
                : request<Batch>('/batches/' + batch.id)
                    .then(show)
                    .catch(() => show(batch))
            }
          >
            CDSS 模拟发布记录
          </Button>
          <Button href="/hcm-results.html" target="_blank">
            交互试算
          </Button>
        </Space>
      }
    >
      {data.mapping && (
        <Space wrap style={{ marginBottom: 12 }}>
          <Button type={mapped ? 'primary' : 'default'} onClick={() => toggle(true)}>
            转换结果
          </Button>
          <Button type={!mapped ? 'primary' : 'default'} onClick={() => toggle(false)}>
            原始快照
          </Button>
          <Link to="/templates/graph/hcm">三级模板与映射</Link>
          {mp && (
            <Tag color={mp.stale ? 'red' : 'blue'}>
              {mp.stale ? '已过期，请重新转换' : '预研版本 ' + mp.version.slice(0, 10)}
            </Tag>
          )}
        </Space>
      )}
      <br />
      <Space wrap style={{ marginBottom: 12 }}>
        <b>
          {graph
            ? view.graph.nodes.length + ' 节点 · ' + view.graph.edges.length + ' 关系'
            : rules.length + ' 条规则 · ' + Object.values(tests).flat().length + ' 个合成用例'}
        </b>
        <Select
          style={{ width: 165 }}
          value={filter}
          onChange={choose}
          options={[
            { value: '', label: graph ? '全部临床分类' : '全部类别' },
            ...(graph
              ? Object.values(topics).map((t) => ({ value: t.id, label: t.name }))
              : data.categories.map(([value, label]) => ({ value, label }))),
          ]}
        />
        <Input.Search
          allowClear
          placeholder="搜索概念、场景或人群"
          onChange={(e) => search(e.target.value)}
          style={{ width: 230 }}
        />
        <span>
          匹配 {rows.length} 条{graph ? '陈述 · 可缩放、拖动和点击节点' : ''}
        </span>
      </Space>
      {graph && rows.length > 0 && <Network data={view} facts={rows} select={select} />}
      <Table<Fact>
        size="small"
        rowKey="id"
        dataSource={rows}
        pagination={{ pageSize: 10, showSizeChanger: false }}
        columns={[
          {
            title: graph ? '临床分类' : '规则类别',
            width: 125,
            render: (_, s) => (
              <>
                {graph ? topics[s.topic].name : category(rule(s)!)}
                {mp && (
                  <div style={{ overflowWrap: 'anywhere' }}>
                    {graph ? mp.facts[s.id].model : mp.rules[rule(s)!.id].rule_category}
                  </div>
                )}
                <br />
                <Tag color="cyan">预研数据</Tag>
              </>
            ),
          },
          {
            title: graph ? '临床概念' : '触发场景',
            width: 190,
            render: (_, s) => (
              <>
                <Button
                  style={{ whiteSpace: 'normal', height: 'auto', textAlign: 'left', padding: 0 }}
                  type="link"
                  onClick={() => select(s)}
                >
                  {graph ? s.attributes['标准概念'] : s.scenario}
                </Button>
                <br />
                {s.population}
              </>
            ),
          },
          {
            title: graph ? '原文陈述' : '全部触发条件',
            render: (_, s) =>
              graph
                ? s.claim
                : rule(s)!.conditions.map((c, i) => (
                    <div key={i}>
                      {c.field} {c.op} {c.value} {c.unit}
                    </div>
                  )),
          },
          {
            title: graph ? '来源与状态' : '复核提示',
            render: (_, s) =>
              graph ? (
                <>
                  {mp && (
                    <div>
                      <CodingTag coding={mp.facts[s.id].coding} />
                    </div>
                  )}
                  {s.attributes['来源版本']}
                  <br />
                  <Tag color={s.included ? 'green' : 'orange'}>
                    {(mp?.facts[s.id].eligible ?? s.included) ? '模拟纳入' : s.included ? '暂缓' : s.verdict}
                  </Tag>
                </>
              ) : (
                rule(s)!.action
              ),
          },
          {
            title: '查看',
            width: 105,
            render: (_, s) => (
              <Space direction="vertical">
                <Button size="small" onClick={() => select(s)}>
                  {graph ? '原文详情' : '试算记录'}
                </Button>
                {rule(s) && link(s)}
              </Space>
            ),
          },
        ]}
      />
      <Drawer width={540} title="预研数据 · 证据与规则" open={!!selected} onClose={() => select(undefined)}>
        {selected && (
          <>
            <Tag color="gold">AI 初筛 · {selected.verdict}</Tag>
            <h3>{selected.scenario}</h3>
            {mp && (
              <Card size="small" title={mp.facts[selected.id].model + ' · ' + mp.facts[selected.id].relation}>
                <p>
                  挂码对象　{mp.facts[selected.id].codedName}{' '}
                  <CodingTag coding={mp.facts[selected.id].coding} />
                </p>
                {draft &&
                  mp.rules[draft.id].condition_json.leaves
                    .filter((v) => v.coding)
                    .map((v, i) => (
                      <p key={i}>
                        {v.lab_name} → {v.coding?.term} <Tag color="green">{v.lab_code}</Tag>
                      </p>
                    ))}
                {Object.entries({
                  ...mp.facts[selected.id].properties,
                  ...mp.facts[selected.id].extension,
                }).map(([k, v]) => (
                  <p key={k}>
                    {k}　{v}
                  </p>
                ))}
                <p>{mp.facts[selected.id].issues.join('、')}</p>
                {draft && <p>规则校验　{mp.rules[draft.id].issues.join('、')}</p>}
              </Card>
            )}
            {selected.claim}
            <p>
              {selected.title} · 切片起始页 {selected.page}
            </p>
            <Card size="small">{selected.quote}</Card>
            {selected.pdf && (
              <a href={selected.pdf.url} target="_blank" rel="noreferrer">
                查看同版 PDF 对应页
              </a>
            )}
            {selected.web.map((v, i) => (
              <p key={i}>{v.note}</p>
            ))}
            {draft && (
              <>
                <h3>
                  {category(draft)} · {draft.population}
                </h3>
                {draft.action}
                <p>{link(selected)}</p>
                {tests[draft.id].map((v, i) => (
                  <Card size="small" key={i}>
                    <Tag>{v.result}</Tag>
                    {v.case}
                    <br />
                    {Object.entries(v.inputs)
                      .map(([f, x]) => f + ' ' + x.value + x.unit)
                      .join(' / ')}
                  </Card>
                ))}
              </>
            )}
          </>
        )}
      </Drawer>
      <Drawer title="CDSS 模拟发布 · 预研数据" open={!!receipt} onClose={() => show(undefined)}>
        {receipt && (
          <>
            <Alert type="info" title="仅本地演练，未写入正式 CDSS" />
            <h3>
              {receipt.id} · {receipt.status}
            </h3>
            {receipt.counts.statement ?? receipt.counts.facts} 条陈述 ·{' '}
            {receipt.counts.draft ?? receipt.counts.rules} 条规则 · {Object.keys(receipt.receipts).length}{' '}
            项回执
            {receipt.events.map((e, i) => (
              <p key={i}>
                {e.status}　{e.detail}
              </p>
            ))}
          </>
        )}
      </Drawer>
    </Card>
  );
}
