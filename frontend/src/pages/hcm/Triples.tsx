import { useState } from 'react';
import { Input, Table, Tag, Space, Select, Empty, Segmented, Button } from 'antd';
import { Link } from 'react-router-dom';
import type { Report } from './Mapping';

const labels: Record<string, string> = {
  name: '名称',
  code: '编码',
  topic: '临床分类',
  evidence_text: '证据原文',
  source_name: '来源文献',
  description: '描述',
  examPlanDesc: '检查方案',
};
export function Attributes({ values }: { values: Record<string, string> }) {
  const entries = Object.entries(values).filter(([, v]) => v);
  return entries.length ? (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'max-content minmax(0,1fr)',
        gap: '6px 18px',
        marginBlock: 8,
      }}
    >
      {entries.map(([k]) => (
        <div key={k} style={{ display: 'contents' }}>
          <span style={{ color: '#526879' }}>{labels[k] || k}</span>
          <span style={{ overflowWrap: 'anywhere' }}>{values[k]}</span>
        </div>
      ))}
    </div>
  ) : (
    <span>暂无赋值</span>
  );
}
export default function Triples({ r, controls }: { r: Report; controls: React.ReactNode }) {
  const [layer, choose] = useState('HCM'),
    [query, search] = useState(''),
    [rel, setRel] = useState('');
  const [mode, setMode] = useState('模板定义');
  const layers = Object.keys(r.layers);
  const models = { ...r.registry.models, ...r.registry.extensionModels };
  const nodes = new Map(r.graph.nodes.map((n) => [n.id, n]));
  const rows = r.graph.edges.map((e, i) => {
    const f = r.facts[e.evidence],
      spec = r.specs[f.topic],
      source = nodes.get(e.source)!,
      target = nodes.get(e.target)!;
    const relation = r.registry.relations[e.relation];
    return {
      ...e,
      key: i,
      f,
      spec,
      start: source.label,
      end: target.label,
      entity: models[target.kind]?.name || target.kind,
      sourceKind: source.kind,
      kind: target.kind,
      predicate: relation?.relationName || e.relation,
      sourceType: models[source.kind]?.name || source.kind,
      entityProps: target.properties,
      attrs: e.properties || {},
      schema: relation?.rel_properties || [],
    };
  });
  const selected = rows
    .sort(
      (a, b) =>
        Number(a.relation === 'HAS_CLINICAL_GUIDELINES') - Number(b.relation === 'HAS_CLINICAL_GUIDELINES'),
    )
    .filter((x) => layers.indexOf(x.spec.layer) <= layers.indexOf(layer));
  const options = new Map(selected.map((x) => [x.relation, x.predicate]));
  const visible = selected.filter(
    (x) =>
      (!rel || x.relation === rel) &&
      [x.start, x.end, x.kind, x.entity, x.predicate, x.relation, x.spec.name, x.f.scenario]
        .join(' ')
        .toLowerCase()
        .includes(query.toLowerCase().trim()),
  );
  const groups = new Map<string, typeof rows>();
  for (const x of visible) {
    const key = [x.sourceKind, x.relation, x.kind].join('/');
    const group = groups.get(key);
    if (group) group.push(x);
    else groups.set(key, [x]);
  }
  const fields = (kind: string) => models[kind]?.fields.map((k) => labels[k] || k).join('、') || '暂无';
  return (
    <>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(210px,1fr))', gap: 12 }}>
        {layers.map((k, i) => {
          const items = rows.filter((x) => x.spec.layer === k);
          const types = new Set(items.flatMap((x) => [x.kind, x.sourceKind]));
          return (
            <button
              key={k}
              type="button"
              aria-pressed={layer === k}
              onClick={() => {
                choose(k);
                setRel('');
                search('');
              }}
              style={{
                textAlign: 'left',
                cursor: 'pointer',
                borderRadius: 10,
                padding: 16,
                background: layer === k ? '#eefaf7' : 'white',
                border: layer === k ? '1px solid #08867c' : '1px solid #d9e4eb',
                color: '#17344a',
              }}
            >
              <strong style={{ fontSize: 16 }}>{['01　通用', '02　心血管专科', '03　HCM 专病'][i]}</strong>
              <p>
                本层涉及 {types.size} 类实体 · {new Set(items.map((x) => x.relation)).size} 类关系
              </p>
              <small>本层属性　{[...r.layers[k], ...r.options.layers[k]].join('、')}</small>
            </button>
          );
        })}
      </div>
      <p>
        下层沿用上层的实体、关系和属性。模板按本批映射使用的实体类型与关系归并，切换到预研实例可查看属性值和证据。疾病定义保留在起始实体上。
      </p>
      <Space wrap style={{ marginBottom: 12 }}>
        <Segmented options={['模板定义', '预研实例']} value={mode} onChange={setMode} />
        <Select
          style={{ width: 200 }}
          value={rel}
          onChange={setRel}
          options={[
            { value: '', label: '全部关系' },
            ...Array.from(options, ([value, label]) => ({ value, label })),
          ]}
        />
        <Input
          allowClear
          style={{ width: 250 }}
          placeholder="搜索实体、关系或临床场景"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
        <span>
          {groups.size} 种结构 · {visible.length} 条实例（含来源关系）
        </span>
      </Space>
      {mode === '模板定义' ? (
        <Table
          size="small"
          rowKey={(g) => String(g[0].key)}
          dataSource={Array.from(groups.values())}
          pagination={{ pageSize: 10, showSizeChanger: false }}
          scroll={{ x: 800 }}
          expandable={{
            expandedRowRender: (g) => (
              <div style={{ maxWidth: 900, overflowWrap: 'anywhere' }}>
                <p>
                  <b>起始实体属性　</b>
                  {fields(g[0].sourceKind)}
                </p>
                <p>
                  <b>关系属性　</b>
                  {g[0].schema.map((a) => a.name || a.code).join('、') || '暂无'}
                </p>
                <p>
                  <b>目标实体属性　</b>
                  {fields(g[0].kind)}
                </p>
                <p>
                  <b>抽取场景　</b>
                  {[...new Set(g.map((x) => x.spec.name))].join('、')}
                </p>
                <Button
                  type="link"
                  onClick={() => {
                    setRel(g[0].relation);
                    setMode('预研实例');
                  }}
                >
                  查看该关系的预研实例
                </Button>
              </div>
            ),
          }}
          columns={[
            { title: '起始实体类型', render: (_, g) => g[0].sourceType },
            { title: '关系', render: (_, g) => <Tag color="cyan">→ {g[0].predicate} →</Tag> },
            { title: '目标实体类型', render: (_, g) => g[0].entity },
            {
              title: '属性数量（起始 / 关系 / 目标）',
              render: (_, g) =>
                [
                  models[g[0].sourceKind]?.fields.length || 0,
                  g[0].schema.length,
                  models[g[0].kind]?.fields.length || 0,
                ].join(' / '),
            },
            { title: '涉及层级', render: (_, g) => [...new Set(g.map((x) => x.spec.layer))].join('、') },
            { title: '实例示例', render: (_, g) => [g[0].start, g[0].predicate, g[0].end].join(' → ') },
          ]}
        />
      ) : (
        <Table
          size="small"
          dataSource={visible}
          pagination={{ pageSize: 10, showSizeChanger: false }}
          scroll={{ x: 810 }}
          locale={{ emptyText: <Empty description="未找到对应三元组" /> }}
          expandable={{
            expandedRowRender: (x) => (
              <div style={{ padding: 12 }}>
                <h3>
                  {x.start}　→　{x.predicate}　→　{x.end}
                </h3>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit,minmax(280px,1fr))',
                    gap: 24,
                  }}
                >
                  <section>
                    <b>起始实体属性</b>
                    <Attributes values={nodes.get(x.source)!.properties} />
                    <b>目标实体属性</b>
                    <Attributes values={x.entityProps} />
                  </section>
                  <section>
                    <b>关系属性</b>
                    <p>{x.schema.map((a) => a.name || a.code).join('、') || '此关系未定义专属属性'}</p>
                    <Attributes values={x.attrs} />
                  </section>
                </div>
                <b>抽取与证据属性 · {x.spec.name}</b>
                <Attributes values={x.f.fields} />
                <Link to={'/knowledge-data/graph?source=hcm-research&statement=' + x.evidence}>
                  查看已保存版本的原文
                </Link>
                　<Link to={'/hcm-lab?page=template&topic=' + x.spec.id}>编辑检索条件</Link>
              </div>
            ),
          }}
          columns={[
            {
              title: '起始实体（主语）',
              render: (_, x) => (
                <>
                  {x.start}
                  <br />
                  <Tag>{x.sourceType}</Tag>
                </>
              ),
            },
            {
              title: '关系（谓语）',
              render: (_, x) => (
                <>
                  <Tag color="cyan">→ {x.predicate} →</Tag>
                  <br />
                  <small>{x.relation}</small>
                </>
              ),
            },
            {
              title: '目标实体（宾语）',
              render: (_, x) => (
                <>
                  {x.end}
                  <br />
                  <Tag color="blue">{x.entity}</Tag>
                </>
              ),
            },
            {
              title: '属性与场景',
              render: (_, x) => (
                <>
                  {x.f.scenario}
                  <br />
                  <small>
                    实体属性 {Object.keys(x.entityProps).length} · 关系属性 {Object.keys(x.attrs).length}
                  </small>
                </>
              ),
            },
            {
              title: '定义层',
              render: (_, x) => (
                <Tag color={x.spec.layer === layer ? 'green' : 'default'}>
                  {x.spec.layer}
                  {x.spec.layer !== layer ? ' · 继承' : ''}
                </Tag>
              ),
            },
          ]}
        />
      )}
      <details style={{ padding: 12, border: '1px solid #dae6eb', borderRadius: 8 }}>
        <summary style={{ cursor: 'pointer', fontWeight: 600 }}>配置各层属性与目标实体类型</summary>
        {controls}
      </details>
    </>
  );
}
