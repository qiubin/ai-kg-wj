import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeftOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import { Button, Empty, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { TableColumnType } from 'antd';
import { SeqTable } from '../../../components/SeqTable';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { EvidenceSource, RuleCategoryConfig, listRuleCategoryConfigs, listRuleLeafKinds } from '../../../api/knowledge';
import { CategoryConfigDrawer } from './CategoryConfigDrawer';
import { errDetail } from '../ruleWorkbench/shared';

/**
 * 规则配置页：维护规则分类与证据来源。
 * 分类固定为内置的疑似疾病 / 鉴别诊断；每个分类勾选「用疾病的哪些关系当证据」。
 */
export default function RuleCategoryConfigPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [configs, setConfigs] = useState<RuleCategoryConfig[]>([]);
  const [sources, setSources] = useState<EvidenceSource[]>([]);
  const [loading, setLoading] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [activeCategory, setActiveCategory] = useState('suspected');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [nextConfigs, nextSources] = await Promise.all([listRuleCategoryConfigs(), listRuleLeafKinds()]);
      setConfigs(nextConfigs);
      setSources(nextSources);
    } catch (e) {
      message.error('加载规则分类配置失败：' + errDetail(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // 从规则中心「分类与依据配置」带 category 参数进入时，直接打开对应分类的编辑抽屉。
  const requestedCategory = searchParams.get('category');
  useEffect(() => {
    if (!requestedCategory || loading || configs.length === 0) return;
    if (configs.some((c) => c.category === requestedCategory)) {
      setActiveCategory(requestedCategory);
      setDrawerOpen(true);
      setSearchParams({}, { replace: true });
    }
  }, [requestedCategory, loading, configs, searchParams, setSearchParams]);

  const openEdit = useCallback((category: string) => {
    setActiveCategory(category);
    setDrawerOpen(true);
  }, []);

  const closeDrawer = () => {
    setDrawerOpen(false);
  };

  const sourceByKind = Object.fromEntries(sources.map((s) => [s.kind, s]));

  const columns: TableColumnType<RuleCategoryConfig>[] = [
    {
      title: '分类',
      dataIndex: 'display_name',
      width: 220,
      render: (_, cfg) => (
        <Space direction="vertical" size={2}>
          <Typography.Text strong>{cfg.display_name}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {cfg.description}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '编码',
      dataIndex: 'category',
      width: 140,
      render: (value: string) => <span className="tpl-code">{value}</span>,
    },
    {
      title: '证据来源（图谱关系 → 可用 / 已入规则）',
      dataIndex: 'enabled_item_kinds',
      width: 420,
      render: (_, cfg) => (
        <Space size={[4, 6]} wrap>
          {cfg.category === 'differential' && cfg.differential_stats && (
            <Tooltip
              title={`DISEASE_HAS_DIFFERENTIAL ｜ 图谱 ${cfg.differential_stats.edges_total} 条 → 已入图 ${cfg.differential_stats.edges_active} → 可用 ${cfg.differential_stats.eligible} → 已生成规则 ${cfg.differential_stats.rules_count} 条`}
            >
              <Tag color="cyan" style={{ margin: 0 }}>
                鉴别图谱边 · 可用 {cfg.differential_stats.eligible} · 规则 {cfg.differential_stats.rules_count}
              </Tag>
            </Tooltip>
          )}
          {(cfg.enabled_item_kinds || []).map((kind) => {
            const meta = sourceByKind[kind];
            const stats = cfg.stats?.[kind];
            const label = meta?.label || kind;
            const isDiff = cfg.category === 'differential';
            const tip = isDiff
              ? `鉴别规则允许的叶子类型 · 当前鉴别规则已用 ${stats?.used_in_rules ?? 0} 项`
              : meta
              ? `${meta.relation_type} ｜ 图谱 ${stats?.edges_total ?? 0} 条 → 已入图 ${stats?.edges_active ?? 0} → 可用 ${stats?.eligible ?? 0} → 已用于规则 ${stats?.used_in_rules ?? 0}`
              : undefined;
            return (
              <Tooltip key={kind} title={tip}>
                <Tag color={isDiff ? 'default' : 'processing'} style={{ margin: 0 }}>
                  {isDiff
                    ? `${label} · 已用 ${stats?.used_in_rules ?? 0}`
                    : `${label} · 可用 ${stats?.eligible ?? 0} · 已用 ${stats?.used_in_rules ?? 0}`}
                </Tag>
              </Tooltip>
            );
          })}
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, cfg) => (
        <Button size="small" icon={<SettingOutlined />} onClick={() => openEdit(cfg.category)}>
          编辑
        </Button>
      ),
    },
  ];

  return (
    <div className="tpl-main">
      <div className="tpl-main-header">
        <div>
          <h2 className="tpl-main-title">规则配置</h2>
          <div className="tpl-meta-row">
            <span>共 {configs.length} 个内置分类</span>
            <span>证据来源 = 疾病在图谱里的关系，已接入引擎：检验依据 / 检查依据 / 症状</span>
          </div>
        </div>

        <Space size={8} wrap>
          <Button onClick={()=>navigate('/rules/hcm-templates')}>预研 · HCM 扩展模板</Button>
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/rules')}>
            返回规则中心
          </Button>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </Space>
      </div>

      <div className="tpl-table-wrap">
        <SeqTable<RuleCategoryConfig>
          className="borderless-table"
          size="middle"
          rowKey="category"
          loading={loading}
          dataSource={configs}
          columns={columns}
          scroll={{ x: 900 }}
          pagination={false}
          onRow={(cfg) => ({
            onDoubleClick: () => openEdit(cfg.category),
            style: { cursor: 'pointer' },
          })}
          locale={{
            emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无规则分类配置" />,
          }}
        />
      </div>

      <CategoryConfigDrawer
        open={drawerOpen}
        category={activeCategory}
        configs={configs}
        sources={sources}
        onClose={closeDrawer}
        onUpdated={async () => {
          await load();
        }}
      />
    </div>
  );
}
