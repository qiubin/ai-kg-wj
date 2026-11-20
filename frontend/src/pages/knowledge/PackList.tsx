import { DatabaseOutlined, DeleteOutlined, EditOutlined, PartitionOutlined, PlusOutlined, QuestionCircleOutlined } from '@ant-design/icons';
import { Button, Card, Input, Modal, Popconfirm, Space, Table, Tag, Tooltip, Typography, message } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  deleteTemplateGroup,
  getTemplateGroupStats,
  type GraphTemplateGroup,
  type KnowledgeTemplate,
  type PackStats,
} from '../../api/knowledge';
import { DictManager } from '../settings/DictManager';

/**
 * 知识模板列表（图谱知识模板页第一层）：疾病 / 中医 …
 * 统计口径：节点/关系为抽取产出（按类别归属统计 active 数据，跨模板共享类会重复计入）。
 */
export function PackList({
  groups,
  templates,
  onManage,
  onAdd,
  onEdit,
  onChanged,
  loading,
}: {
  groups: GraphTemplateGroup[];
  templates: KnowledgeTemplate[];
  onManage: (groupId: string) => void;
  onAdd: () => void;
  onEdit: (groupId: string) => void;
  onChanged: () => void;
  loading: boolean;
}) {
  const [stats, setStats] = useState<Record<string, PackStats>>({});
  const [query, setQuery] = useState('');
  const [dictPack, setDictPack] = useState<GraphTemplateGroup | null>(null);

  // 无字典域的纯编辑分组（公共）不进知识模板列表。
  const visibleGroups = useMemo(
    () => groups.filter((g) => g.categories.length > 0 || g.dict_sources.length > 0),
    [groups],
  );
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q
      ? visibleGroups.filter((g) => g.name.toLowerCase().includes(q) || g.description.toLowerCase().includes(q))
      : visibleGroups;
  }, [visibleGroups, query]);

  // 模板数量少，并行拉统计；失败留空不阻塞列表。
  useEffect(() => {
    visibleGroups.forEach((g) => {
      getTemplateGroupStats(g.id)
        .then((s) => setStats((prev) => ({ ...prev, [g.id]: s })))
        .catch(() => { /* 统计展示失败不阻塞 */ });
    });
  }, [visibleGroups]);

  const handleDelete = async (g: GraphTemplateGroup) => {
    try {
      await deleteTemplateGroup(g.id);
      message.success(`知识模板「${g.name}」已删除`);
      onChanged();
    } catch (err) {
      const resp = err && typeof err === 'object' && 'response' in err ? err.response : null;
      const data = resp && typeof resp === 'object' && 'data' in resp ? resp.data : null;
      const detail = data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string'
        ? data.detail : '删除失败';
      message.error(detail);
    }
  };

  const columns = [
    {
      title: '知识模板',
      width: 150,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) => (
        <Typography.Text strong style={{ fontSize: 14 }}>{g.name}</Typography.Text>
      ),
    },
    {
      title: '模型',
      width: 70,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) => <Typography.Text>{stats[g.id]?.templates ?? '—'}</Typography.Text>,
    },
    {
      title: '节点',
      width: 80,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) => <Typography.Text>{stats[g.id]?.nodes ?? '—'}</Typography.Text>,
    },
    {
      title: '关系',
      width: 80,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) => <Typography.Text>{stats[g.id]?.relationships ?? '—'}</Typography.Text>,
    },
    {
      title: '字典词条',
      width: 100,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) =>
        g.categories.length === 0 ? <Typography.Text type="secondary">—</Typography.Text>
          : <Typography.Text>{stats[g.id]?.dict_terms?.toLocaleString() ?? '—'}</Typography.Text>,
    },
    {
      title: '默认抽取模型',
      width: 150,
      align: 'center' as const,
      ellipsis: true,
      render: (_: unknown, g: GraphTemplateGroup) => {
        const tpl = templates.find((t) => t.id === g.default_template_id);
        return tpl ? <Typography.Text>{tpl.name}</Typography.Text>
          : <Typography.Text type="danger">未配置</Typography.Text>;
      },
    },
    {
      title: '操作',
      width: 300,
      align: 'center' as const,
      render: (_: unknown, g: GraphTemplateGroup) => (
        <Space size={4}>
          <Button type="link" size="small" icon={<PartitionOutlined />} onClick={() => onManage(g.id)}>
            图谱模型
          </Button>
          <Button type="link" size="small" icon={<DatabaseOutlined />} onClick={() => setDictPack(g)}>
            字典数据
          </Button>
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => onEdit(g.id)}>
            编辑
          </Button>
          <Popconfirm
            title={`删除知识模板「${g.name}」？`}
            description="知识模板下仍有图谱模型时会被拒绝（先删除或转移模型）"
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={() => handleDelete(g)}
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
        <div style={{ marginBottom: 12 }}>
          <Space size={6}>
            <Typography.Title level={5} style={{ margin: 0 }}>图谱知识模板</Typography.Title>
            <Tooltip title="知识模板 = 图谱模型 + 字典知识数据 + 默认抽取模型；文档抽取时选模板即用整套配置。节点/关系为抽取产出统计（按类别归属，跨模板共享类会重复计入）。">
              <QuestionCircleOutlined style={{ color: '#94A3B8', cursor: 'help' }} />
            </Tooltip>
          </Space>
        </div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 12, flexWrap: 'wrap' }}>
          <Input.Search
            allowClear
            placeholder="搜索知识模板"
            onSearch={setQuery}
            onChange={(e) => !e.target.value && setQuery('')}
            style={{ width: 240 }}
          />
          <Button type="primary" icon={<PlusOutlined />} onClick={onAdd}>新建知识模板</Button>
        </div>
        <Table
          size="small"
          rowKey="id"
          columns={columns}
          dataSource={filtered}
          loading={loading}
          pagination={false}
          onRow={(g) => ({ onDoubleClick: () => onManage(g.id), style: { cursor: 'pointer' } })}
          locale={{ emptyText: <Typography.Text type="secondary">暂无知识模板</Typography.Text> }}
        />
      </Card>
      <Modal
        title={dictPack ? `字典知识数据 · ${dictPack.name}` : ''}
        open={dictPack !== null}
        onCancel={() => setDictPack(null)}
        footer={null}
        width={900}
      >
        {dictPack && <DictManager sourceCodes={dictPack.dict_sources} />}
      </Modal>
    </>
  );
}
