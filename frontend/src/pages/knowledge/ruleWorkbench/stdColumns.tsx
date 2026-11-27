import { CheckOutlined, CloseOutlined, EditOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tag, Typography, message } from 'antd';
import {
  BasisStandard,
  approveBasisStandard,
  rejectBasisStandard,
} from '../../../api/knowledge';
import { KIND_META, normalRangeExplain, plainJudgmentText } from './shared';
import { ReviewNote } from './ReviewNote';

export function buildStdColumns(handlers: {
  openEditStandard: (s: BasisStandard) => void;
  loadAll: () => Promise<void>;
}) {
  const { openEditStandard, loadAll } = handlers;
  return [
    {
      title: '指标名称',
      key: 'item',
      width: 210,
      render: (_: unknown, s: BasisStandard) => {
        const km = KIND_META[s.item_kind] || KIND_META.lab;
        return (
          <Space size={6}>
            <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
            <Typography.Text strong>{s.item_name}</Typography.Text>
          </Space>
        );
      },
    },
    {
      title: '怎样算异常',
      key: 'judgment',
      width: 220,
      render: (_: unknown, s: BasisStandard) => (
        <Typography.Text strong style={{ color: '#0f766e' }}>
          {plainJudgmentText(s.judgment, s.item_kind)}
        </Typography.Text>
      ),
    },
    {
      title: '参考正常区间',
      key: 'normal_ref',
      width: 240,
      render: (_: unknown, s: BasisStandard) => {
        if (s.item_kind === 'lab') {
          return s.reference_range ? (
            <Space orientation="vertical" size={0}>
              <Typography.Text strong>{s.reference_range}</Typography.Text>
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                参考区间（线上以化验单为准）
              </Typography.Text>
            </Space>
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              按医院化验单范围（可点修改补充参考值）
            </Typography.Text>
          );
        }
        return (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {normalRangeExplain(s.judgment, s.item_kind)}
          </Typography.Text>
        );
      },
    },
    {
      title: '指南原文依据',
      dataIndex: 'evidence_text',
      key: 'evidence',
      ellipsis: true,
      render: (text: string, s: BasisStandard) => (
        <Typography.Text ellipsis={{ tooltip: text }} style={{ fontSize: 13 }}>
          {text || '—'}
          {s.source_name ? ` （《${s.source_name}》）` : ''}
        </Typography.Text>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 210,
      render: (st: string, s: BasisStandard) => (
        <ReviewNote status={st} reviewedBy={s.reviewed_by} blockingReasons={s.blocking_reasons} />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 190,
      render: (_: unknown, s: BasisStandard) => (
        <Space size={6}>
          {(s.status === 'pending' || s.status === 'stale') && (
            <Button
              size="small"
              type="primary"
              icon={<CheckOutlined />}
              onClick={async () => {
                await approveBasisStandard(s.id);
                message.success(`已通过：${s.item_name}`);
                void loadAll();
              }}
            >
              通过
            </Button>
          )}
          <Button size="small" icon={<EditOutlined />} onClick={() => openEditStandard(s)}>
            修改
          </Button>
          <Popconfirm
            title={`确认不采用「${s.item_name}」？`}
            okText="确认"
            cancelText="取消"
            onConfirm={async () => {
              await rejectBasisStandard(s.id, '人工不采用');
              message.success('已移除');
              void loadAll();
            }}
          >
            <Button size="small" type="text" danger icon={<CloseOutlined />} />
          </Popconfirm>
        </Space>
      ),
    },
  ];
}
