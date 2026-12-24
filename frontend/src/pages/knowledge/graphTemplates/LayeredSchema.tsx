import { useEffect, useState } from 'react';
import { Alert, Button, Card, Form, Input, Modal, Segmented, Select, Space, Table, Tag, message } from 'antd';
import { Link } from 'react-router-dom';
import { request, failure } from '../../hcm/client';

type Field = { name?: string; code: string };
type Edge = {
  sourceClassCode: string;
  targetClassCode: string;
  relationName: string;
  relationCode: string;
  rel_properties?: Field[];
};
type Item = {
  id: string;
  research: boolean;
  layer: string;
  topic?: string;
  payload: {
    node_classes: { className: string; classCode: string; properties: Field[] }[];
    relation_templates?: Edge[];
  };
};
type Schema = { version: string; layers: string[]; items: Item[] };
const labels = (fields?: Field[]) => fields?.map((p) => p.name || p.code).join('、') || '暂无';
export default function LayeredSchema({ openBase }: { openBase: (id: string) => void }) {
  const [data, set] = useState<Schema>(),
    [layer, choose] = useState('HCM'),
    [q, search] = useState(''),
    [edit, select] = useState<Item>(),
    [busy, wait] = useState(false);
  const load = () => request<Schema>('/graph-schema').then(set).catch(failure);
  useEffect(() => {
    void load();
  }, []);
  if (!data)
    return (
      <Card>
        <Button onClick={load}>加载疾病图谱</Button>
      </Card>
    );
  const items = data.items.filter((x) => data.layers.indexOf(x.layer) <= data.layers.indexOf(layer));
  const entities = items.flatMap((item) => item.payload.node_classes.map((n) => ({ ...n, item })));
  const names = new Map(entities.map((n) => [n.classCode, n.className]));
  const edges = items.flatMap((x) => x.payload.relation_templates || []);
  const rows = entities
    .map((n) => ({
      ...n,
      relations: edges.filter((e) => e.sourceClassCode === n.classCode || e.targetClassCode === n.classCode),
    }))
    .filter((n) =>
      [
        n.classCode,
        n.className,
        labels(n.properties),
        ...n.relations.flatMap((e) => [e.relationName, e.relationCode, labels(e.rel_properties)]),
      ]
        .join(' ')
        .toLowerCase()
        .includes(q.trim().toLowerCase()),
    )
    .sort((a, b) => Number(b.item.research) - Number(a.item.research));
  const node = edit?.payload.node_classes[0],
    edge = edit?.payload.relation_templates?.[0];
  const boundary = edge?.rel_properties?.findIndex((p) => p.code === '出处') ?? -1;
  return (
    <Card
      title={
        <Space wrap>
          <Link to="/templates/graph">图谱模板</Link> / 疾病图谱 <Tag color="orange">分层预研</Tag>
        </Space>
      }
    >
      <Space wrap>
        <Segmented
          value={layer}
          onChange={choose}
          options={data.layers.map((value, i) => ({ value, label: ['通用', '心血管专科', 'HCM 专病'][i] }))}
        />
        <Link to="/templates/graph/hcm">三元组实例与转换</Link>
        <Link to="/hcm-lab?page=template">专病抽取配置</Link>
      </Space>
      <p>疾病图谱与公共实体由上层传给下层。展开实体可查看出入关系和属性。预研修改只写入本地预研库。</p>
      <Space wrap style={{ marginBottom: 14 }}>
        <Input
          allowClear
          placeholder="搜索实体、关系、属性"
          value={q}
          onChange={(e) => search(e.target.value)}
        />
        本层及继承项共 {entities.length} 类实体 · {edges.length} 条关系定义
      </Space>
      <Table
        size="small"
        rowKey="classCode"
        dataSource={rows}
        pagination={{ pageSize: 12 }}
        scroll={{ x: 740 }}
        expandable={{
          expandedRowRender: (r) => (
            <div style={{ padding: 10 }}>
              <p>
                <b>实体属性　</b>
                {labels(r.properties)}
              </p>
              {r.relations.map((e, i) => (
                <div style={{ borderTop: '1px solid #dde6ef', paddingBlock: 8 }} key={i}>
                  {names.get(e.sourceClassCode) || e.sourceClassCode} → <b>{e.relationName}</b> →{' '}
                  {names.get(e.targetClassCode) || e.targetClassCode || '不限'}　
                  <small>{e.relationCode}</small>
                  <div>关系属性　{labels(e.rel_properties)}</div>
                </div>
              ))}
            </div>
          ),
        }}
        columns={[
          {
            title: '实体类型',
            render: (_, n) => (
              <>
                {n.className}　{n.item.research && <Tag color="orange">预研</Tag>}
                <br />
                <small>{n.classCode}</small>
              </>
            ),
          },
          { title: '定义层', render: (_, n) => n.item.layer + (layer === n.item.layer ? '' : ' · 继承') },
          { title: '实体属性', render: (_, n) => n.properties.length },
          { title: '关联关系', render: (_, n) => n.relations.length },
          {
            title: '操作',
            render: (_, n) => (
              <Space>
                <Button type="link" onClick={() => (n.item.research ? select(n.item) : openBase(n.item.id))}>
                  {n.item.research ? '编辑预研结构' : '正式模板详情'}
                </Button>
                {n.item.topic && <Link to={'/hcm-lab?page=template&topic=' + n.item.topic}>抽取配置</Link>}
              </Space>
            ),
          },
        ]}
      />
      {edit && node && edge && (
        <Modal open title={edit.layer + ' · 编辑预研三元组'} footer={null} onCancel={() => select(undefined)}>
          <Alert
            type="info"
            message="修改将影响本层和所有下层。保存后请在三元组实例与转换中预览变化，不会自动发布。"
          />
          <Form
            layout="vertical"
            key={node.classCode}
            initialValues={{
              name: node.className,
              relation: edge.relationName,
              entityFields: node.properties.slice(3).map((p) => p.code),
              relationFields: edge.rel_properties?.slice(boundary + 1).map((p) => p.code),
            }}
            onFinish={async (values) => {
              wait(true);
              try {
                set(
                  await request<Schema>(
                    '/graph-schema',
                    { ...values, code: node.classCode, version: data.version },
                    true,
                  ),
                );
                select(undefined);
                message.success('预研结构已保存');
              } catch (e) {
                failure(e);
              } finally {
                wait(false);
              }
            }}
          >
            <p>
              疾病（Disease） → {edge.relationCode} → {node.classCode}
            </p>
            <Form.Item label="关系名称" name="relation" rules={[{ required: true }]}>
              <Input maxLength={60} />
            </Form.Item>
            <Form.Item label="目标实体名称" name="name" rules={[{ required: true }]}>
              <Input maxLength={60} />
            </Form.Item>
            <Form.Item
              label="附加实体属性"
              name="entityFields"
              extra={'内置属性　' + labels(node.properties.slice(0, 3))}
            >
              <Select mode="tags" placeholder="输入属性后回车" />
            </Form.Item>
            <Form.Item
              label="附加关系属性"
              name="relationFields"
              extra={'内置属性　' + labels(edge.rel_properties?.slice(0, boundary + 1))}
            >
              <Select mode="tags" placeholder="输入属性后回车" />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={busy}>
              保存预研结构
            </Button>
          </Form>
        </Modal>
      )}
    </Card>
  );
}
