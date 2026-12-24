import { CheckOutlined, CloseOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { TableColumnType } from 'antd';
import {
  GeneratedRule,
  GeneratedRuleLeaf,
  LeafRole,
  rejectGeneratedRule,
} from '../../../api/knowledge';
import { leafKey } from '../../../utils/ruleEvaluator';
import { KIND_META, LEAF_ROLE_META, isRuleApprovable, plainJudgmentText } from './shared';
import { ReviewNote } from './ReviewNote';

const WRAPPED_TAG_STYLE = {
  margin: 0,
  whiteSpace: 'normal' as const,
  wordBreak: 'break-word' as const,
  overflowWrap: 'anywhere' as const,
  height: 'auto',
  lineHeight: '20px',
  padding: '2px 8px',
  maxWidth: '100%',
  display: 'inline-block',
};

function renderLeafTag(leaf: GeneratedRuleLeaf, idx: number, showRole = false) {
  const km = KIND_META[leaf.item_kind || 'lab'] || KIND_META.lab;
  const role: LeafRole = leaf.leaf_role || 'MATCH';
  const kindLabel =
    role === 'SUGGEST_TEST'
      ? leaf.item_kind === 'lab'
        ? '建议检验'
        : '建议检查'
      : km.label;
  const judgeTxt =
    role === 'SUGGEST_TEST'
      ? ''
      : `（${plainJudgmentText(leaf.judgment, leaf.item_kind)}${
          leaf.reference_range ? ` · 参考 ${leaf.reference_range}` : ''
        }）`;
  return (
    <Tag
      key={leafKey(leaf, idx)}
      color={showRole ? undefined : km.color}
      style={{
        ...WRAPPED_TAG_STYLE,
        ...(showRole
          ? {
              color: '#0f172a',
              background: '#fff',
              borderColor: LEAF_ROLE_META[role]?.border || '#cbd5e1',
            }
          : {}),
      }}
    >
      <span style={{ fontWeight: 600 }}>{kindLabel}</span>：{leaf.lab_name}
      {judgeTxt}
    </Tag>
  );
}

function groupLeavesForDisplay(leaves: GeneratedRuleLeaf[]) {
  const groups = new Map<number, GeneratedRuleLeaf[]>();
  leaves.forEach((leaf, idx) => {
    const gno = Number(leaf.group_no || idx + 1);
    const list = groups.get(gno) || [];
    list.push(leaf);
    groups.set(gno, list);
  });
  return [...groups.entries()].sort((a, b) => a[0] - b[0]);
}

function SuspectedConditionCell({ rule }: { rule: GeneratedRule }) {
  const leaves = rule.condition.leaves || [];
  const isAllGroups = rule.condition.logic_mode === 'all_groups';
  const grouped = groupLeavesForDisplay(leaves);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0, width: '100%' }}>
      {rule.population_scope && <div><Tag color="blue">{rule.population_scope_label || rule.population_scope}</Tag></div>}
      {isAllGroups ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
          {grouped.map(([gno, items], gIdx) => (
            <div
              key={gno}
              style={{
                padding: '6px 8px',
                borderRadius: 6,
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                display: 'flex',
                flexDirection: 'column',
                gap: 4,
                minWidth: 0,
              }}
            >
              <div style={{ fontSize: 11, color: '#64748b', fontWeight: 600 }}>
                {gIdx > 0 ? '且 · ' : ''}第 {gIdx + 1} 组（{items.length > 1 ? '组内任满足 1 项' : '必满足'}）
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, minWidth: 0 }}>
                {items.map((leaf, idx) => (
                  <span key={leafKey(leaf, idx)} style={{ display: 'inline-flex', alignItems: 'center', gap: 4, maxWidth: '100%' }}>
                    {idx > 0 && <span style={{ color: '#0e7490', fontSize: 12, fontWeight: 600 }}>或</span>}
                    {renderLeafTag(leaf, idx)}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 5, minWidth: 0 }}>
          {leaves.map((leaf, idx) => (
            <div key={leafKey(leaf, idx)} style={{ display: 'flex', alignItems: 'flex-start', gap: 6, maxWidth: '100%', minWidth: 0 }}>
              <span style={{ color: '#94a3b8', fontSize: 12, lineHeight: '24px', flexShrink: 0 }}>
                {idx === 0 ? '•' : rule.min_hit === 1 ? '或' : '+'}
              </span>
              {renderLeafTag(rule.condition.type === 'or' && leaf.source_phrase
                ? { ...leaf, lab_name: leaf.source_phrase } : leaf, idx)}
            </div>
          ))}
        </div>
      )}
      {rule.llm_reason && (
        <Typography.Text type="secondary" style={{ fontSize: 13, lineHeight: 1.55, wordBreak: 'break-word' }}>
          说明：{rule.llm_reason}
        </Typography.Text>
      )}
      {rule.quality_flags?.includes('rule_scope_incomplete') && (
        <Typography.Text type="warning" style={{ fontSize: 12 }}>
          原文限定尚未完整映射到标准，暂不可执行。
        </Typography.Text>
      )}
    </div>
  );
}

function RuleActionCell(props: {
  rule: GeneratedRule;
  setDetailRuleId: (id: string) => void;
  handleApproveRule: (rule: GeneratedRule) => void;
  openEditRule: (rule: GeneratedRule) => void;
  loadAll: () => Promise<void>;
}) {
  const { rule, setDetailRuleId, handleApproveRule, openEditRule, loadAll } = props;
  const blocked = !isRuleApprovable(rule);
  return (
    <Space size={2} wrap className="review-actions">
      <Button type="link" size="small" onClick={() => setDetailRuleId(rule.id)}>
        详情
      </Button>
      {(rule.status === 'pending' || rule.status === 'stale') &&
        (blocked ? (
          <Tooltip title={rule.flag_labels?.join('；') || '请先核对条件及来源'}>
            <span>
              <Button size="small" type="primary" icon={<CheckOutlined />} disabled>
                通过
              </Button>
            </span>
          </Tooltip>
        ) : (
          <Button
            size="small"
            type="primary"
            icon={<CheckOutlined />}
            onClick={() => void handleApproveRule(rule)}
          >
            通过
          </Button>
        ))}
      <Button type="link" size="small" onClick={() => void openEditRule(rule)}>
        修改
      </Button>
      <Popconfirm
        title="确认不采用这条规则？"
        okText="确认"
        cancelText="取消"
        onConfirm={async () => {
          await rejectGeneratedRule(rule.id, '人工不采用');
          message.success('已移除');
          void loadAll();
        }}
      >
        <Button size="small" type="text" danger title="不采用" aria-label="不采用" icon={<CloseOutlined />} />
      </Popconfirm>
    </Space>
  );
}

export function buildRuleColumns(handlers: {
  setDetailRuleId: (id: string) => void;
  handleApproveRule: (rule: GeneratedRule) => void;
  openEditRule: (rule: GeneratedRule) => void;
  loadAll: () => Promise<void>;
}): TableColumnType<GeneratedRule>[] {
  const { setDetailRuleId, handleApproveRule, openEditRule, loadAll } = handlers;
  return [
    {
      title: '疑似组合条件',
      key: 'leaves',
      render: (_: unknown, r: GeneratedRule) => <SuspectedConditionCell rule={r} />,
    },
    {
      title: '触发要求 / 分级',
      key: 'min_hit',
      width: 155,
      render: (_: unknown, r: GeneratedRule) => {
        const leaves = r.condition.leaves || [];
        const isAllGroups = r.condition.logic_mode === 'all_groups';
        const groupCount = groupLeavesForDisplay(leaves).length;
        const tier = r.condition.tier || 'confirm';
        const boost = r.condition.boost_score ?? (tier === 'early' ? 25 : 35);
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <Typography.Text strong style={{ fontSize: 13 }}>
              {isAllGroups
                ? `全部 ${groupCount} 组均满足`
                : r.min_hit >= leaves.length
                ? `全部 ${leaves.length} 项同时满足`
                : `${leaves.length} 项中满足 ${r.min_hit} 项`}
            </Typography.Text>
            {isAllGroups && (
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                组间且 · 组内任一
              </Typography.Text>
            )}
            <div>
              <Tag color={tier === 'early' ? 'orange' : 'blue'} style={{ margin: 0, fontSize: 11 }}>
                {tier === 'early' ? `早期疑似 +${boost}` : `确诊强信号 +${boost}`}
              </Tag>
            </div>
          </div>
        );
      },
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (st: string, r: GeneratedRule) => (
        <ReviewNote status={st} reviewedBy={r.reviewed_by} blockingReasons={r.blocking_reasons} blocked={!isRuleApprovable(r)} />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 186,
      fixed: 'right',
      render: (_: unknown, r: GeneratedRule) => (
        <RuleActionCell
          rule={r}
          setDetailRuleId={setDetailRuleId}
          handleApproveRule={handleApproveRule}
          openEditRule={openEditRule}
          loadAll={loadAll}
        />
      ),
    },
  ];
}

export function buildDifferentialRuleColumns(handlers: {
  setDetailRuleId: (id: string) => void;
  handleApproveRule: (rule: GeneratedRule) => void;
  openEditRule: (rule: GeneratedRule) => void;
  loadAll: () => Promise<void>;
}): TableColumnType<GeneratedRule>[] {
  const { setDetailRuleId, handleApproveRule, openEditRule, loadAll } = handlers;
  return [
    {
      title: '待鉴别疾病 B',
      key: 'target_disease',
      width: 139,
      render: (_: unknown, r: GeneratedRule) => {
        const mustRuleOut = (r.priority || r.condition.priority) === 'MUST_RULE_OUT';
        const targetName = r.target_disease_name || r.condition.target_disease_name || '未命名目标病';
        const targetCode = r.target_disease_code || r.condition.target_disease_code;
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <Typography.Text strong style={{ fontSize: 13 }}>
              {targetName}
            </Typography.Text>
            {targetCode && (
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                {targetCode}
              </Typography.Text>
            )}
            <div>
              <Tag color={mustRuleOut ? 'red' : 'default'} style={{ margin: 0, fontSize: 11 }}>
                {mustRuleOut ? '高危必排' : '常规鉴别'}
              </Tag>
              {r.population_scope && <Tag color="blue">{r.population_scope_label || r.population_scope}</Tag>}
            </div>
          </div>
        );
      },
    },
    {
      title: '鉴别判断依据（支持 / 排除）',
      key: 'diff_leaves',
      render: (_: unknown, r: GeneratedRule) => {
        const leaves = r.condition.leaves || [];
        const roles: LeafRole[] = ['SUPPORT_TARGET', 'RULE_OUT_TARGET', 'SUGGEST_TEST'];
        const blocked = !isRuleApprovable(r);
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0, width: '100%' }}>
            {roles.map((role) => {
              const items = leaves.filter((lf) => (lf.leaf_role || 'SUPPORT_TARGET') === role);
              if (items.length === 0) return null;
              const meta = blocked
                ? { color: '#92400e', bg: '#fffbeb', border: '#fde68a', label: '待核对线索' }
                : LEAF_ROLE_META[role];
              return (
                <div
                  key={role}
                  style={{
                    padding: '5px 8px',
                    borderRadius: 6,
                    background: meta.bg,
                    border: `1px solid ${meta.border}`,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                    minWidth: 0,
                  }}
                >
                  <span style={{ fontSize: 11, fontWeight: 600, color: meta.color }}>
                    {meta.label}（{items.length}）
                    {!blocked && role === 'SUPPORT_TARGET' && items.length >= 2 && ' · 需联合满足'}
                  </span>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, minWidth: 0 }}>
                    {items.map((leaf, idx) => renderLeafTag(leaf, idx, true))}
                  </div>
                </div>
              );
            })}
            {blocked && r.blocking_reasons?.length ? (
              <Typography.Text type="warning" style={{ fontSize: 12 }}>{r.blocking_reasons.join('；')}</Typography.Text>
            ) : r.diff_summary && (
              <Typography.Text type="secondary" style={{ fontSize: 12, lineHeight: 1.45, wordBreak: 'break-word' }}>
                临床鉴别要点：{r.diff_summary}
              </Typography.Text>
            )}
          </div>
        );
      },
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (st: string, r: GeneratedRule) => (
        <ReviewNote status={st} reviewedBy={r.reviewed_by} blockingReasons={r.blocking_reasons} blocked={!isRuleApprovable(r)} />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 186,
      fixed: 'right',
      render: (_: unknown, r: GeneratedRule) => (
        <RuleActionCell
          rule={r}
          setDetailRuleId={setDetailRuleId}
          handleApproveRule={handleApproveRule}
          openEditRule={openEditRule}
          loadAll={loadAll}
        />
      ),
    },
  ];
}
