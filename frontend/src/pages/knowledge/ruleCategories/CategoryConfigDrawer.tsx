import { useEffect, useState } from 'react';
import { ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import { Button, Drawer, Select, Space, Tag, Tooltip, Typography, message } from 'antd';
import {
  EvidenceSource,
  EvidenceSourceStats,
  RuleCategory,
  RuleCategoryConfig,
  resetRuleCategoryConfig,
  updateRuleCategoryConfig,
} from '../../../api/knowledge';
import { errDetail } from '../ruleWorkbench/shared';

/** 一条证据来源的统计：图谱 → 已入图 → 可用 → 已用于规则。 */
function SourceStatsLine({ stats }: { stats?: EvidenceSourceStats }) {
  if (!stats) return <Typography.Text type="secondary">暂无统计</Typography.Text>;
  const parts = [
    `图谱 ${stats.edges_total} 条`,
    `已入图 ${stats.edges_active}`,
    `可用 ${stats.eligible}`,
    `已用于规则 ${stats.used_in_rules}`,
  ];
  return (
    <Tooltip title="可用 = 内置入选规则（只取确诊角色 / 症状须有引句等）过滤后，实际能进候选池的边数">
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {parts.join(' → ')}
      </Typography.Text>
    </Tooltip>
  );
}

/**
 * 规则分类设置：勾选该分类用疾病的哪些关系当证据。
 * 分类固定为内置的疑似疾病 / 鉴别诊断；入选规则是内置质量门槛，不在此开放。
 */
export function CategoryConfigDrawer(props: {
  open: boolean;
  category: RuleCategory;
  configs: RuleCategoryConfig[];
  /** 可勾选的证据来源（含未接入引擎、仅登记配置的项） */
  sources: EvidenceSource[];
  onClose: () => void;
  onUpdated: (focusCategory?: string) => Promise<void>;
}) {
  const { open, category, configs, sources, onClose, onUpdated } = props;
  const [saving, setSaving] = useState(false);
  const [enabledKinds, setEnabledKinds] = useState<string[]>([]);

  const sourceByKind = Object.fromEntries(sources.map((s) => [s.kind, s]));
  const currentCfg = configs.find((c) => c.category === category);
  const unsupportedSelected = enabledKinds
    .map((k) => sourceByKind[k])
    .filter((s) => s && !s.engine_supported);

  useEffect(() => {
    if (!open || !currentCfg) return;
    setEnabledKinds([...(currentCfg.enabled_item_kinds || [])]);
  }, [open, currentCfg]);

  const handleSave = async () => {
    if (!currentCfg || saving) return;
    setSaving(true);
    try {
      await updateRuleCategoryConfig(currentCfg.category, {
        enabled_item_kinds: enabledKinds,
      });
      message.success(`已保存「${currentCfg.display_name}」的证据来源配置`);
      await onUpdated(currentCfg.category);
      onClose();
    } catch (e) {
      message.error('保存配置失败：' + errDetail(e));
    } finally {
      setSaving(false);
    }
  };

  const handleReset = async () => {
    if (!currentCfg || saving) return;
    setSaving(true);
    try {
      await resetRuleCategoryConfig(currentCfg.category);
      message.success('已恢复默认配置');
      await onUpdated(currentCfg.category);
    } catch (e) {
      message.error('恢复默认失败：' + errDetail(e));
    } finally {
      setSaving(false);
    }
  };

  const title = currentCfg ? `规则分类设置 · ${currentCfg.display_name}` : '规则分类设置';

  return (
    <Drawer
      title={
        <Space size={8}>
          <SettingOutlined />
          <span>{title}</span>
        </Space>
      }
      size={600}
      open={open}
      onClose={onClose}
      extra={
        currentCfg ? (
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => void handleReset()} loading={saving}>
              恢复默认
            </Button>
            <Button
              type="primary"
              onClick={() => void handleSave()}
              loading={saving}
              disabled={enabledKinds.length === 0}
            >
              保存配置
            </Button>
          </Space>
        ) : undefined
      }
    >
      {currentCfg ? (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            {currentCfg.description}
          </Typography.Text>

          <div>
            <Typography.Text strong style={{ display: 'block', marginBottom: 4 }}>
              证据来源（检验依据 / 检查依据 / 症状已接入规则引擎）：
            </Typography.Text>
            <Typography.Text type="secondary" style={{ display: 'block', fontSize: 11.5, marginBottom: 8 }}>
              勾选 = 起草规则时从这条关系的连线里挑条件。未接入引擎的来源只保存配置，不影响起草与已有规则；取消同理。
            </Typography.Text>
            {currentCfg.rule_template === 'differential' && (
              <Typography.Text type="secondary" style={{ display: 'block', fontSize: 11.5, marginBottom: 8 }}>
                鉴别诊断规则只用已接入引擎的检验依据 / 检查依据 / 症状起草，其余来源仅登记配置。
              </Typography.Text>
            )}
            {sources.filter((s) => s.in_template).length === 0 && (
              <Typography.Text type="warning" style={{ display: 'block', fontSize: 11.5, marginBottom: 8 }}>
                图谱模板未声明引擎支持的证据关系（检验 / 检查 / 症状），请先同步图谱模板或完成抽取。
              </Typography.Text>
            )}
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              value={enabledKinds}
              onChange={(vals) => setEnabledKinds(vals.map(String))}
              options={sources.map((s) => ({
                value: s.kind,
                label: `${s.label} · ${s.relation_type}${s.engine_supported ? '' : '（未接入引擎）'}`,
                disabled: !s.in_template,
              }))}
              placeholder="选择要用疾病的哪些关系当证据"
              style={{ width: '100%' }}
              notFoundContent="图谱模板里没有可用的证据关系"
            />
            {unsupportedSelected.length > 0 && (
              <Typography.Text type="warning" style={{ display: 'block', fontSize: 11.5, marginTop: 4 }}>
                已勾选 {unsupportedSelected.map((s) => s.label).join('、')}：尚未接入规则引擎，仅保存配置，不产生规则。
              </Typography.Text>
            )}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 10 }}>
              {enabledKinds.map((k) => {
                const meta = sourceByKind[k];
                if (!meta) return null;
                return (
                  <div
                    key={k}
                    style={{
                      padding: '8px 10px',
                      borderRadius: 6,
                      background: '#f8fafc',
                      border: '1px solid #e2e8f0',
                    }}
                  >
                    <Space size={6} wrap>
                      <span style={{ fontWeight: 500 }}>{meta.label}</span>
                      <Tag color="geekblue" style={{ margin: 0, fontSize: 11 }}>
                        {meta.relation_type}
                      </Tag>
                      {!meta.engine_supported && (
                        <Tag color="warning" style={{ margin: 0, fontSize: 11 }}>
                          未接入引擎
                        </Tag>
                      )}
                    </Space>
                    <div style={{ marginTop: 4 }}>
                      <SourceStatsLine stats={currentCfg.stats?.[k]} />
                    </div>
                    {meta.judgment && (
                      <div style={{ fontSize: 11.5, color: '#64748b', marginTop: 2 }}>判定：{meta.judgment}</div>
                    )}
                    {!meta.engine_supported && meta.unsupported_reason && (
                      <div style={{ fontSize: 11.5, color: '#b45309', marginTop: 2 }}>{meta.unsupported_reason}</div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          <div>
            <Space size={6} wrap>
              <Tag color="green" style={{ margin: 0 }}>
                内置质量门槛
              </Tag>
              <Typography.Text style={{ fontSize: 12.5 }}>
                只取「确诊依据」角色 · 症状须有指南引句 · 症状仅补给有客观依据的疾病 · 每病最多补 3 条症状
              </Typography.Text>
            </Space>
            <div style={{ fontSize: 11.5, color: '#8c8c8c', marginTop: 2 }}>
              上述过滤在起草与手工候选池中始终生效（不可配置），「可用 N」即按此口径现算。
            </div>
          </div>
        </Space>
      ) : (
        <Typography.Text type="secondary">未找到该规则分类，请刷新后重试。</Typography.Text>
      )}
    </Drawer>
  );
}
