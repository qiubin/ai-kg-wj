import { ArrowLeftOutlined, DeleteOutlined, EditOutlined, PlusOutlined, StarFilled, StarOutlined } from '@ant-design/icons';
import { Button, Card, Empty, Input, Modal, Popconfirm, Segmented, Space, Table, Tag, Typography, message } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  getTemplateGroupStats,
  type GraphTemplateGroup,
  type KnowledgeTemplate,
  type PackStats,
} from '../../api/knowledge';
import { graphTemplateGroup } from '../../utils/graphTemplateGroups';
import { DictManager } from '../settings/DictManager';

const TYPE_COLORS: Record<string, string> = { disease: 'blue', tcm: 'green', shared: 'default' };
const TYPE_LABELS: Record<string, string> = { disease: '疾病', tcm: '中医', shared: '公共' };

/** 图谱知识模板主页：图谱模型扁平列表（类型只是属性列，不再分层导航）。 */
export function ModelList({
  templates,
  groups,
  packName,
  onBack,
  onOpen,
  onAdd,
  onEdit,
  onDelete,
  onSetDefault,
  savingDefault,
}: {
  templates: KnowledgeTemplate[];
  groups: GraphTemplateGroup[];
  packName: string;
  onBack: () => void;
  onOpen: (t: KnowledgeTemplate) => void;
  onAdd: () => void;
  onEdit: (t: KnowledgeTemplate) => void;
  onDelete: (t: KnowledgeTemplate) => void;
  onSetDefault: (t: KnowledgeTemplate) => void;
  savingDefault: boolean;
}) {
  const [query, setQuery] = useState('');
  const [dictOpen, setDictOpen] = useState(false);
  const [dictType, setDictType] = useState<string>('disease');
  const [stats, setStats] = useState<Record<string, PackStats>>({});

  // 知识模板类型（疾病/中医）的字典规模，供字典弹窗展示；列表不占列。
  const packTypes = useMemo(
    () => groups.filter((g) => g.categories.length > 0 || g.dict_sources.length > 0),
    [groups],
  );
  useEffect(() => {
    packTypes.forEach((g) => {
      getTemplateGroupStats(g.id)
        .then((s) => setStats((prev) => ({ ...prev, [g.id]: s })))
        .catch(() => { /* 统计展示失败不阻塞 */ });
    });
  }, [packTypes]);

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return templates
      .map((t) => {
        const classes = t.payload.node_classes as { classCode?: string; properties?: unknown[] }[] | undefined;
        const root = Array.isArray(classes) ? classes[0] : undefined;
        return {
          key: t.id,
          template: t,
          name: t.name,
          typeId: graphTemplateGroup(t, groups),
          code: String(root?.classCode ?? ''),
          relationCount: Array.isArray(t.payload.relation_templates) ? t.payload.relation_templates.length : 0,
          propertyCount: root?.properties?.length ?? 0,
        };
      })
      .filter((r) => !q || `${r.name} ${r.code}`.toLowerCase().includes(q));
  }, [templates, groups, query]);

  const defaultByType: Record<string, string> = {};
  groups.forEach((g) => { if (g.default_template_id) defaultByType[g.id] = g.default_template_id; });

  const dictGroup = packTypes.find((g) => g.id === dictType) ?? packTypes[0];

  const columns = [
    {
      title: '图谱模型',
      dataIndex: 'name',
      align: 'center' as const,
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    { title: '类编码', dataIndex: 'code', width: 170, align: 'center' as const },
    { title: '关系', dataIndex: 'relationCount', width: 70, align: 'center' as const },
    { title: '属性', dataIndex: 'propertyCount', width: 70, align: 'center' as const },
    {
      title: '默认抽取',
      width: 100,
      align: 'center' as const,
      render: (_: unknown, r: { template: KnowledgeTemplate; typeId: string }) =>
        defaultByType[r.typeId] === r.template.id ? (
          <Tag icon={<StarFilled />} color="gold" bordered={false}>默认</Tag>
        ) : null,
    },
    {
      title: '操作',
      width: 300,
      align: 'center' as const,
      render: (_: unknown, r: { template: KnowledgeTemplate; typeId: string }) => (
        <Space size={4}>
          <Button type="link" size="small" onClick={() => onOpen(r.template)}>结构</Button>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => onEdit(r.template)}>编辑</Button>
          {defaultByType[r.typeId] !== r.template.id && (
            <Button
              type="link" size="small" icon={<StarOutlined />} disabled={savingDefault}
              onClick={() => onSetDefault(r.template)}
              title="设为该类型的默认抽取模型"
            >
              设为默认
            </Button>
          )}
          <Popconfirm
            title={`删除图谱模型「${r.template.name}」？`}
            description="已抽取的图谱数据不受影响"
            okText="删除" okType="danger" cancelText="取消"
            onConfirm={() => onDelete(r.template)}
          >
            <Button danger type="link" size="small" icon={<DeleteOutlined />}>删除</Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <>
      <Card size="small">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 12, flexWrap: 'wrap' }}>
          <Space direction="vertical" size={2}>
            <Typography.Title level={5} style={{ margin: 0 }}>{packName} · 图谱模型</Typography.Title>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              图谱模型 = 节点类与关系的结构定义；字典知识数据与默认抽取模型按类型（疾病/中医）绑定，抽取时选类型即用整套配置。
            </Typography.Text>
          </Space>
          <Space>
            <Button icon={<ArrowLeftOutlined />} onClick={onBack}>返回知识模板</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={onAdd}>新建图谱模型</Button>
          </Space>
        </div>
        <Input.Search
          allowClear
          placeholder="搜索模型名 / 类编码"
          onSearch={setQuery}
          onChange={(e) => !e.target.value && setQuery('')}
          style={{ maxWidth: 320, marginBottom: 10 }}
        />
        <Table
          size="middle"
          columns={columns}
          dataSource={rows}
          pagination={{ pageSize: 15, showTotal: (t) => `共 ${t} 个模型` }}
          onRow={(r) => ({ onDoubleClick: () => onOpen(r.template), style: { cursor: 'pointer' } })}
          locale={{ emptyText: <Empty description="暂无图谱模型" /> }}
        />
      </Card>
      <Modal
        title="字典知识数据"
        open={dictOpen}
        onCancel={() => setDictOpen(false)}
        footer={null}
        width={900}
      >
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Space>
            <Segmented
              value={dictType}
              onChange={(v) => setDictType(String(v))}
              options={packTypes.map((g) => ({
                value: g.id,
                label: `${TYPE_LABELS[g.id] || g.name}（${(stats[g.id]?.dict_terms ?? 0).toLocaleString()} 词条）`,
              }))}
            />
          </Space>
          {dictGroup && <DictManager sourceCodes={dictGroup.dict_sources} />}
        </Space>
      </Modal>
    </>
  );
}
