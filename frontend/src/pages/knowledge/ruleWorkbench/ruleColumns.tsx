import { CheckOutlined, CloseOutlined, EditOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tag, Typography, message } from 'antd';
import {
  GeneratedRule,
  rejectGeneratedRule,
} from '../../../api/knowledge';
import { leafKey } from '../../../utils/ruleEvaluator';
import { KIND_META, plainJudgmentText } from './shared';
import { ReviewNote } from './ReviewNote';

export function buildRuleColumns(handlers: {
  setDetailRuleId: (id: string) => void;
  handleApproveRule: (rule: GeneratedRule) => void;
  openEditRule: (rule: GeneratedRule) => void;
  loadAll: () => Promise<void>;
}) {
  const { setDetailRuleId, handleApproveRule, openEditRule, loadAll } = handlers;
  return [
    {
      title: '组合诊断条件（基于单项指标自动生成）',
      key: 'leaves',
      render: (_: unknown, r: GeneratedRule) => {
        const leaves = r.condition.leaves || [];
        return (
          <Space orientation="vertical" size={4}>
            <Space wrap size={[6, 6]}>
              {leaves.map((leaf, idx) => {
                const km = KIND_META[leaf.item_kind || 'lab'] || KIND_META.lab;
                return (
                  <span key={leafKey(leaf, idx)} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                    {idx > 0 && <span style={{ color: '#94a3b8', marginRight: 2 }}>+</span>}
                    <Tag color={km.color} style={{ margin: 0 }}>
                      {km.label}：{leaf.lab_name}（{plainJudgmentText(leaf.judgment, leaf.item_kind)}
                      {leaf.reference_range ? ` · 参考 ${leaf.reference_range}` : ''}）
                    </Tag>
                  </span>
                );
              })}
            </Space>
            {r.llm_reason && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                说明：{r.llm_reason}
              </Typography.Text>
            )}
          </Space>
        );
      },
    },
    {
      title: '触发要求',
      key: 'min_hit',
      width: 140,
      render: (_: unknown, r: GeneratedRule) => {
        const total = (r.condition.leaves || []).length;
        return (
          <Typography.Text>
            {r.min_hit >= total ? `全部 ${total} 项同时满足` : `${total} 项中满足 ${r.min_hit} 项`}
          </Typography.Text>
        );
      },
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 210,
      render: (st: string, r: GeneratedRule) => (
        <ReviewNote status={st} reviewedBy={r.reviewed_by} blockingReasons={r.blocking_reasons} />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 260,
      render: (_: unknown, r: GeneratedRule) => (
        <Space size={6}>
          <Button size="small"  onClick={() => setDetailRuleId(r.id)}>
            详情
          </Button>
          {(r.status === 'pending' || r.status === 'stale') && (
            <Button
              size="small"
              type="primary"
              icon={<CheckOutlined />}
              onClick={() => void handleApproveRule(r)}
            >
              通过
            </Button>
          )}
          <Button size="small" icon={<EditOutlined />} onClick={() => void openEditRule(r)}>
            修改
          </Button>
          <Popconfirm
            title="确认不采用这条组合规则？"
            okText="确认"
            cancelText="取消"
            onConfirm={async () => {
              await rejectGeneratedRule(r.id, '人工不采用');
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
