import { CheckOutlined, CloseOutlined, EditOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tag, Tooltip, Typography, message } from 'antd';
import {
  BasisStandard,
  approveBasisStandard,
  rejectBasisStandard,
} from '../../../api/knowledge';
import { KIND_META, isStandardBlocked, normalRangeExplain, plainJudgmentText } from './shared';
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
      width: 140,
      render: (_: unknown, s: BasisStandard) => {
        const km = KIND_META[s.item_kind] || KIND_META.lab;
        return (
          <Space orientation="vertical" size={3}>
            <Space size={4} wrap>
              <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
              {s.population_scope ? (
                <Tag color="purple" style={{ margin: 0 }}>{s.population_scope_label || s.population_scope}</Tag>
              ) : null}
            </Space>
            <Typography.Text strong>{s.item_name}</Typography.Text>
          </Space>
        );
      },
    },
    {
      title: '判定条件与参考范围',
      key: 'judgment',
      width: 174,
      render: (_: unknown, s: BasisStandard) => (
        <Space orientation="vertical" size={3}>
          <Typography.Text strong style={{ color: '#0f766e' }}>
            {s.quality_flags?.includes('derived_measure_requires_context')
              ? '暂停判定，需核对指标及条件'
              : plainJudgmentText(s.judgment, s.item_kind)}
          </Typography.Text>
          <span className="table-subtext">
            {s.quality_flags?.includes('standard_source_invalid') ? '请核对来源后重新起草'
              : s.quality_flags?.includes('derived_measure_requires_context') ? '请核对指标定义、人群和原文条件'
              : s.item_kind !== 'lab' ? normalRangeExplain(s.judgment, s.item_kind)
              : s.reference_range ? `参考区间 ${s.reference_range}（以本院化验单为准）`
              : '按医院化验单范围，可点修改补充参考值'}
          </span>
        </Space>
      ),
    },
    {
      title: '指南原文依据',
      dataIndex: 'evidence_text',
      key: 'evidence',
      render: (text: string, s: BasisStandard) => (
        <Typography.Paragraph
          ellipsis={{ rows: 2, expandable: 'collapsible', symbol: expanded => expanded ? '收起' : '展开' }}
          style={{ margin: 0, fontSize: 13 }}
        >
          {text || '—'}
          {s.source_name ? ` （《${s.source_name}》）` : ''}
        </Typography.Paragraph>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 96,
      render: (st: string, s: BasisStandard) => (
        <ReviewNote status={st} reviewedBy={s.reviewed_by} blockingReasons={s.blocking_reasons}
          blocked={isStandardBlocked(s)} />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 169,
      fixed: 'right' as const,
      render: (_: unknown, s: BasisStandard) => {
        const blocked = isStandardBlocked(s);
        const editBtn = (
          <Button size="small" disabled={blocked} icon={<EditOutlined />} onClick={() => openEditStandard(s)}>
            修改
          </Button>
        );
        return (
          <Space size={4} wrap className="review-actions">
            {(s.status === 'pending' || s.status === 'stale') && (
              <Button
                size="small"
                type="primary"
                disabled={blocked}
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
            {blocked ? (
              <Tooltip title="该项因条件或来源不完整已被拦截，仅修改阈值无法放行；可点右侧「×」不采用，或在图谱中修正后重新生成">
                {editBtn}
              </Tooltip>
            ) : (
              editBtn
            )}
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
              <Button size="small" type="text" danger title="不采用" aria-label="不采用" icon={<CloseOutlined />} />
            </Popconfirm>
          </Space>
        );
      },
    },
  ];
}
