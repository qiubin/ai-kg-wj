import { CheckOutlined, PlusOutlined, SettingOutlined } from '@ant-design/icons';
import { Alert, Button, Empty, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { TableColumnType } from 'antd';
import { SeqTable } from '../../../components/SeqTable';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { GeneratedRule, RuleCategory, RuleCategoryConfig, approveGeneratedRule } from '../../../api/knowledge';
import { DiseaseBucket, canBatchApprove, errDetail } from './shared';
import { EvidenceReview } from './EvidenceReview';

export function RulesTab(props: {
  ruleCategory: RuleCategory;
  categoryConfig?: RuleCategoryConfig;
  currentDisease: DiseaseBucket;
  rules: GeneratedRule[];
  ruleColumns: TableColumnType<GeneratedRule>[];
  pendingRuleCount: number;
  loadAll: () => Promise<void>;
  setActiveTab: (t: string) => void;
  onManageCategoryConfig: () => void;
  onCreateRule: () => void;
}) {
  const {
    ruleCategory,
    categoryConfig,
    currentDisease,
    rules,
    ruleColumns,
    pendingRuleCount,
    loadAll,
    setActiveTab,
    onManageCategoryConfig,
    onCreateRule,
  } = props;
  const isDiff = (categoryConfig?.rule_template || (ruleCategory === 'differential' ? 'differential' : 'combination')) === 'differential';
  const displayName = categoryConfig?.display_name || (isDiff ? '鉴别诊断规则' : '疑似疾病规则');
  const shortBtnLabel = `新增${displayName.replace(/规则$/, '')}规则`;
  const enabledKinds = categoryConfig?.enabled_item_kinds || [];
  const pendingRules = rules.filter((r) => r.status === 'pending' || r.status === 'stale');
  const approvableRules = pendingRules.filter(canBatchApprove);
  const blockedRuleCount = pendingRules.length - approvableRules.length;

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '10px 14px', gap: 8, overflow: 'auto' }}>
      <Alert
        type="info"
        showIcon
        style={{ padding: '6px 12px' }}
        title={
          categoryConfig?.description ||
          (isDiff
            ? '围绕疑似主疾病 A，严格按配置的证据来源（检验依据 / 检查依据 / 症状）评估待鉴别疾病 B。'
            : '疑似疾病规则用于 CDSS 疑似疾病诊断推荐：满足组合条件时优先提示该疾病，点击「详情」可看图与试算。')
        }
      />

      {/* 证据来源与操作栏：左侧显示证据统计，右侧统一放置操作按钮 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          padding: '8px 12px',
          borderRadius: 6,
          background: '#f8fafc',
          border: '1px solid #e2e8f0',
        }}
      >
        <Space size={6} wrap>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {isDiff ? '鉴别依据' : '规则证据'}
          </Typography.Text>
          {isDiff && categoryConfig?.differential_stats && (
            <Tooltip
              title={`鉴别关系 ${categoryConfig.differential_stats.edges_total} 条，已入图 ${categoryConfig.differential_stats.edges_active} 条。候选病种对仍需核对原文和区分依据。`}
            >
              <Tag color="cyan" style={{ margin: 0 }}>
                候选病种对 {categoryConfig.differential_stats.eligible}
              </Tag>
            </Tooltip>
          )}
          {enabledKinds.length > 0 ? (
            enabledKinds.map((k) => {
              const meta = categoryConfig?.item_kind_meta?.[k];
              const stats = categoryConfig?.stats?.[k];
              const uses = isDiff ? rules.reduce((count, rule) => count + rule.condition.leaves.filter(
                (leaf) => leaf.item_kind === k && leaf.leaf_role !== 'SUGGEST_TEST',
              ).length, 0) : 0;
              const tip = isDiff
                ? `当前病种鉴别规则中使用 ${uses} 次，按条件计数，不含补查和待补证线索`
                : meta
                ? `${meta.relation_type} ｜ 图谱 ${stats?.edges_total ?? 0} 条 → 已入图 ${stats?.edges_active ?? 0} → 可用 ${stats?.eligible ?? 0} → 已用于规则 ${stats?.used_in_rules ?? 0}`
                : undefined;
              return (
                <Tooltip key={k} title={tip}>
                  <Tag color={isDiff ? 'default' : 'processing'} style={{ margin: 0 }}>
                    {categoryConfig?.item_kind_labels?.[k] || k}
                    {isDiff
                      ? ` · 已用 ${uses}`
                      : stats
                      ? ` ${stats.eligible} 可用`
                      : ''}
                  </Tag>
                </Tooltip>
              );
            })
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              默认配置
            </Typography.Text>
          )}
        </Space>
        <Space size={8} wrap style={{ marginLeft: 'auto', justifyContent: 'flex-end' }}>
          <EvidenceReview key={currentDisease.diseaseCode + ruleCategory} disease={currentDisease} category={ruleCategory} rules={rules} />
          <Tooltip title="证据来源的启用在独立配置页维护；入选规则为内置质量门槛">
            <Button size="small" icon={<SettingOutlined />} onClick={onManageCategoryConfig}>
              依据配置
            </Button>
          </Tooltip>
          <Button size="small" icon={<PlusOutlined />} onClick={onCreateRule}>
            {shortBtnLabel}
          </Button>
          {pendingRuleCount > 0 && (
            <Tooltip
              title={
                approvableRules.length === 0
                  ? '待审记录均需单独核对确认'
                  : undefined
              }
            >
              <Button
                size="small"
                type="primary"
                icon={<CheckOutlined />}
                disabled={approvableRules.length === 0}
                onClick={async () => {
                  let approved = 0;
                  const failures: string[] = [];
                  for (const r of approvableRules) {
                    try {
                      await approveGeneratedRule(r.id);
                      approved += 1;
                    } catch (err) {
                      failures.push(errDetail(err));
                    }
                  }
                  await loadAll();
                  if (approved > 0) {
                    message.success(`已通过 ${approved} 条「${displayName}」`);
                  }
                  if (blockedRuleCount > 0) {
                    message.warning(
                      `另有 ${blockedRuleCount} 条需要单独核对或补充证据`,
                    );
                  }
                  if (failures.length > 0) {
                    message.error(`${failures.length} 条审核失败：${failures[0]}`);
                  }
                }}
              >
                批量通过 ({approvableRules.length})
              </Button>
            </Tooltip>
          )}
        </Space>
      </div>

      {rules.length === 0 ? (
        <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Empty
            description={
              ruleCategory === 'differential'
                ? '该主疾病暂无鉴别诊断规则，可点击「新增鉴别规则」或「重新生成规则」从鉴别图谱边生成'
                : ruleCategory === 'suspected'
                ? '该疾病暂无疑似疾病组合规则。单项标准单独统计，需核对来源和适用条件。'
                : `该疾病在「${displayName}」分类下暂无规则，可点击下方按钮手工添加`
            }
          >
            <Space>
              <Button type="primary" icon={<PlusOutlined />} onClick={onCreateRule}>
                {shortBtnLabel}
              </Button>
              {ruleCategory === 'suspected' && (
                <Button onClick={() => setActiveTab('standards')}>
                  查看 {currentDisease.standards.length} 条单项指标标准
                </Button>
              )}
            </Space>
          </Empty>
        </div>
      ) : (
        <div style={{ flex: 1, minHeight: 240 }}>
          <SeqTable
            className="fill-table"
            rowKey="id"
            size="middle"
            columns={ruleColumns}
            key={currentDisease.diseaseCode}
            dataSource={rules}
            scroll={{ x: 760, y: 1 }}
            pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, hideOnSinglePage: true, showSizeChanger: false }}
          />
        </div>
      )}
    </div>
  );
}
