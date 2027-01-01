import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert, Button, Card, Space, Table, Tag } from 'antd';
import { failure, request } from './client';
import type { Report } from './Mapping';

export type Coding = { status: string; match: Term | null; candidates: Term[] };
type Term = { category: string; dictionary: string; term: string; code: string; method: string };
export type RuleProfile = {
  category: string;
  display_name: string;
  topics: string[];
  required: string[];
  action: string;
  minLeaves: number;
  maxLeaves: number;
  missing: string;
};
export type Extension = {
  fields: string[];
  name: string;
  topic: string;
  relation: string;
  statementFields: string[];
};
const roles: Record<string, string> = {
  measurement: '测量值',
  context: '场景条件',
  drug: '用药计划',
  exclusion: '排除因素',
  event: '临床事件',
  interval: '时间窗',
};
export function CodingTag({ coding }: { coding?: Coding }) {
  if (!coding) return null;
  const m = coding.match;
  return m ? (
    <Tag color="green" title={m.dictionary + ' · ' + m.term + ' · ' + m.method}>
      {m.code} · {m.method}
    </Tag>
  ) : (
    <Tag color={coding.candidates.length ? 'gold' : 'default'}>{coding.status}</Tag>
  );
}
export function Models({ data }: { data: Report }) {
  const rows = Object.entries(data.registry.extensionModels)
    .map(([code, v]) => ({ ...v, code, facts: Object.values(data.facts).filter((f) => f.model === code) }))
    .filter((x) => x.facts.length);
  return (
    <>
      <Alert
        type="info"
        title="预研实体类型 · 仅展示当前使用的扩展"
        description="实体按概念合并，各指南的人群、场景、证据和专病属性保存在对应关系。展开查看实际映射。"
      />
      <Table
        rowKey="code"
        size="small"
        dataSource={rows}
        pagination={false}
        expandable={{
          expandedRowRender: (x) =>
            x.facts.map((f, i) => (
              <p key={i}>
                <b>
                  {f.name} · {f.scenario}
                </b>
                　
                {Object.entries(f.extension)
                  .filter(([, v]) => v)
                  .map(([k, v]) => k + '　' + v)
                  .join(' / ')}
                　<CodingTag coding={f.coding} />
              </p>
            )),
        }}
        columns={[
          {
            title: '扩展实体类型',
            render: (_, x) => (
              <>
                {x.name}
                <br />
                <Tag color="cyan">{x.code}</Tag>
              </>
            ),
          },
          { title: '疾病关系', dataIndex: 'relation' },
          { title: '专病属性', render: (_, x) => x.statementFields.join('、') },
          { title: '陈述', render: (_, x) => x.facts.length },
        ]}
      />
    </>
  );
}
export function Dictionary({ data }: { data: Report }) {
  const nodes = data.graph.nodes,
    leaves = Object.values(data.rules).flatMap((r) => r.condition_json.leaves);
  const groups = ['已挂码', '候选待核', '未命中', '无绑定字典'];
  return (
    <>
      <Alert
        type="info"
        title={
          '预研挂码 · ' +
          nodes.length +
          ' 个节点，' +
          leaves.filter((x) => x.lab_code).length +
          ' / ' +
          leaves.length +
          ' 个规则条件关联基础术语'
        }
        description="仅在本地镜像的指定字典域中匹配。预研术语映射保留限定条件，候选不会自动写入。挂码不代表已绑定可执行标准。"
      />
      <p>
        {groups.map((k) => (
          <Tag key={k}>
            {k}　{nodes.filter((n) => n.coding.status === k).length}
          </Tag>
        ))}
      </p>
      <Table
        size="small"
        rowKey="id"
        dataSource={nodes}
        columns={[
          {
            title: '图谱实体',
            render: (_, n) => (
              <>
                {n.label}
                <br />
                <Tag>{n.kind}</Tag>
              </>
            ),
          },
          { title: '字典域', render: (_, n) => n.bindings.join('、') || '—' },
          {
            title: '挂码结果',
            filters: groups.map((value) => ({ value, text: value })),
            onFilter: (v, n) => n.coding.status === v,
            render: (_, n) => <CodingTag coding={n.coding} />,
          },
          {
            title: '标准名称 / 候选',
            render: (_, n) =>
              n.coding.match?.term ||
              n.coding.candidates.map((m) => (
                <div key={m.dictionary + m.code}>
                  {m.term}　{m.code}
                </div>
              )),
          },
        ]}
      />
    </>
  );
}
export default function Profiles() {
  const [data, set] = useState<Report>();
  const [error, fail] = useState(false);
  useEffect(() => {
    request<Report>('/mapping')
      .then(set)
      .catch((e) => {
        failure(e);
        fail(true);
      });
  }, []);
  if (error) return <Alert type="warning" title="预研模板暂不可用，请检查 HCM 数据目录" />;
  if (!data) return <Card loading />;
  const entries = Object.values(data.registry.profiles);
  return (
    <Card
      title={
        <Space wrap>
          <Link to="/rules?source=hcm-research">规则中心</Link> / 肥厚型心肌病规则模板
          <Tag color="orange">预研数据</Tag>
        </Space>
      }
      extra={
        <Space>
          <Link to="/rules/hcm-golden">HCM 15条黄金规则 & SCD计算台</Link>
          <Link to="/rules/categories">正式规则配置</Link>
        </Space>
      }
    >
      <Alert
        type="info"
        title={
          entries.length + ' 类扩展模板 · ' + Object.keys(data.registry.categories).length + ' 类现有配置'
        }
        description="扩展模板只用于本地转换和回放。全部条件需满足，缺少资料或单位不符时暂停判断。展开可查看实例、条件挂码和回放结果。"
      />
      <Table
        rowKey="category"
        pagination={false}
        size="middle"
        dataSource={entries}
        expandable={{
          expandedRowRender: (t) =>
            Object.entries(data.rules)
              .filter(([, r]) => r.sourceCategory === t.category)
              .map(([id, r]) => (
                <Card
                  key={id}
                  size="small"
                  title={<Link to={'/rules?source=hcm-research&statement=' + r.statement}>{r.scenario}</Link>}
                  extra={
                    <Space>
                      <Tag color={r.eligible ? 'green' : 'orange'}>
                        回放 {r.passed}/{r.total}
                      </Tag>
                      <Link
                        to={
                          '/hcm-lab?page=rules&topic=' +
                          data.facts[r.statement].topic +
                          '&category=' +
                          t.category +
                          '&example=' +
                          id
                        }
                      >
                        套用实例
                      </Link>
                    </Space>
                  }
                >
                  {r.condition_json.leaves.map((l, i) => (
                    <p key={i}>
                      <Tag>{roles[l.role]}</Tag>
                      {l.lab_name} {l.judgment.op} {l.judgment.value} {l.judgment.unit}　
                      {l.coding && (
                        <Tag color="green">
                          {l.coding.term} · {l.lab_code}
                        </Tag>
                      )}
                    </p>
                  ))}
                  <p>{r.action}</p>
                  {r.templateErrors.map((e) => (
                    <Tag color="red" key={e}>
                      {e}
                    </Tag>
                  ))}
                </Card>
              )),
        }}
        columns={[
          {
            title: '规则模板',
            render: (_, t) => (
              <>
                {t.display_name}
                <br />
                <Tag color="cyan">{t.category}</Tag>
              </>
            ),
          },
          { title: '证据场景', render: (_, t) => t.topics.map((k) => data.specs[k].name).join('、') },
          {
            title: '必要角色',
            render: (_, t) => (
              <>
                {t.required.map((k) => (
                  <Tag key={k}>{roles[k]}</Tag>
                ))}
                <br />
                {t.minLeaves}–{t.maxLeaves} 个条件
              </>
            ),
          },
          { title: '提示范围', dataIndex: 'action' },
          {
            title: '实例数',
            render: (_, t) => Object.values(data.rules).filter((r) => r.sourceCategory === t.category).length,
          },
        ]}
      />
      <p>
        <Button href="/templates/graph/hcm">查看类别映射与模拟回执</Button>
      </p>
    </Card>
  );
}
