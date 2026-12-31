import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ApartmentOutlined, BranchesOutlined, CheckOutlined, CloudUploadOutlined, ExperimentOutlined, ReloadOutlined, TagsOutlined } from '@ant-design/icons';
import { Button, Empty, Modal, Popconfirm, Segmented, Space, Tooltip, Typography, message } from 'antd';
import type { TableColumnType } from 'antd';
import {
  BasisStandard,
  GeneratedRule,
  RuleCategory,
  RuleCategoryConfig,
  approveGeneratedRule,
  batchApproveBasisStandards,
  generateRuleDrafts,
  listBasisStandards,
  listGeneratedRules,
  listRuleCategoryConfigs,
  rejectGeneratedRule,
  syncRulesToBusiness,
  syncStandardsToBusiness,
} from '../../api/knowledge';
import { DiseaseSidebar } from './ruleWorkbench/DiseaseSidebar';
import { RuleDetailDrawer } from './ruleWorkbench/RuleDetailDrawer';
import { RulesTab } from './ruleWorkbench/RulesTab';
import { StandardsTab } from './ruleWorkbench/StandardsTab';
import { buildDifferentialRuleColumns, buildRuleColumns } from './ruleWorkbench/ruleColumns';
import { buildStdColumns } from './ruleWorkbench/stdColumns';
import { useRuleReviewEditors } from './ruleWorkbench/useRuleReviewEditors';
import { DiseaseBucket, errDetail, isRuleApprovable, isStandardBlocked } from './ruleWorkbench/shared';

type WorkbenchTab = string;

const FALLBACK_CATEGORY_TABS: Array<{ category: string; display_name: string; rule_template: 'combination' | 'differential' }> = [
  { category: 'suspected', display_name: '疑似疾病规则', rule_template: 'combination' },
  { category: 'differential', display_name: '鉴别诊断规则', rule_template: 'differential' },
];

export default function RuleWorkbench() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedCode = searchParams.get('disease_code');
  const linkedDisease = searchParams.get('disease');
  const linkedTab = searchParams.get('tab');
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [batchApprovingStd, setBatchApprovingStd] = useState(false);

  const [rules, setRules] = useState<GeneratedRule[]>([]);
  const [standards, setStandards] = useState<BasisStandard[]>([]);
  const [categoryConfigs, setCategoryConfigs] = useState<RuleCategoryConfig[]>([]);

  // 左侧疾病导航
  const [searchText, setSearchText] = useState('');
  const [onlyPending, setOnlyPending] = useState<'all' | 'pending'>('all');
  const [selectedDiseaseCode, setSelectedDiseaseCode] = useState<string>('');

  // 右侧主列表页签：疑似疾病规则 | 鉴别诊断规则 | 单项指标标准
  const [activeTab, setActiveTab] = useState<WorkbenchTab>('suspected');

  // 详情抽屉（点击列表「详情」打开，内含流程图 + 原文依据 + 交互模拟）
  const [detailRuleId, setDetailRuleId] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [rulePage, stdPage, configs, linkedRules, linkedStandards] = await Promise.all([
        listGeneratedRules({ page: 1, page_size: 500 }),
        listBasisStandards({ page: 1, page_size: 1000 }),
        listRuleCategoryConfigs().catch(() => [] as RuleCategoryConfig[]),
        linkedCode ? listGeneratedRules({ disease_code: linkedCode, page_size: 500 }) : null,
        linkedCode ? listBasisStandards({ disease_code: linkedCode, page_size: 1000 }) : null,
      ]);
      setRules([...new Map([...rulePage.items, ...(linkedRules?.items || [])].map((item) => [item.id, item])).values()]);
      setStandards([...new Map([...stdPage.items, ...(linkedStandards?.items || [])].map((item) => [item.id, item])).values()]);
      setCategoryConfigs(configs);
    } catch (e) {
      message.error('加载数据失败：' + errDetail(e));
    } finally {
      setLoading(false);
    }
  }, [linkedCode]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // 汇总全部疾病（区分疑似疾病规则与鉴别诊断规则）
  const diseaseBuckets = useMemo<DiseaseBucket[]>(() => {
    const map = new Map<string, DiseaseBucket>();
    const ensure = (code: string, name: string) => {
      let b = map.get(code);
      if (!b) {
        b = {
          diseaseCode: code,
          diseaseName: name || code,
          rules: [],
          suspectedRules: [],
          differentialRules: [],
          rulesByCategory: {},
          standards: [],
          pendingCount: 0,
        };
        map.set(code, b);
      }
      return b;
    };

    for (const s of standards) {
      if (s.status === 'rejected') continue;
      // 审核工作台仅展示可直接审核通过的项，不可执行的系统拦截项不进入人工待审队列
      if (s.status !== 'active' && isStandardBlocked(s)) continue;
      const b = ensure(s.disease_code, s.disease_name);
      b.standards.push(s);
      if (s.status === 'pending' || s.status === 'stale') b.pendingCount += 1;
    }
    for (const r of rules) {
      if (r.status === 'rejected') continue;
      if (r.status !== 'active' && !isRuleApprovable(r)) continue;
      const b = ensure(r.disease_code, r.disease_name);
      b.rules.push(r);
      const cat = String(r.rule_category || (r.condition?.logic_mode === 'differential' ? 'differential' : 'suspected')).toLowerCase();
      if (!b.rulesByCategory[cat]) b.rulesByCategory[cat] = [];
      b.rulesByCategory[cat].push(r);
      if (cat === 'differential') {
        b.differentialRules.push(r);
      } else if (cat === 'suspected') {
        b.suspectedRules.push(r);
      }
      if (r.status === 'pending' || r.status === 'stale') b.pendingCount += 1;
    }

    return [...map.values()].sort(
      (a, b) =>
        b.pendingCount - a.pendingCount ||
        b.rules.length - a.rules.length ||
        a.diseaseName.localeCompare(b.diseaseName, 'zh-Hans-CN'),
    );
  }, [rules, standards]);

  const filteredBuckets = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return diseaseBuckets.filter((b) => {
      if (q && !`${b.diseaseName} ${b.diseaseCode}`.toLowerCase().includes(q)) return false;
      if (onlyPending === 'pending' && b.pendingCount === 0) return false;
      return true;
    });
  }, [diseaseBuckets, searchText, onlyPending]);

  const selectDisease = useCallback((bucket: DiseaseBucket | undefined) => {
    if (!bucket) return;
    setSelectedDiseaseCode(bucket.diseaseCode);
    if (bucket.suspectedRules.length > 0) setActiveTab('suspected');
    else if (bucket.differentialRules.length > 0) setActiveTab('differential');
    else setActiveTab('standards');
  }, []);

  const linkedBucket = linkedCode || linkedDisease
    ? diseaseBuckets.find((b) =>
        linkedCode
          ? b.diseaseCode === linkedCode
          : b.diseaseCode === linkedDisease || b.diseaseName === linkedDisease,
      )
    : undefined;

  useEffect(() => {
    if (linkedCode || linkedDisease) {
      setSelectedDiseaseCode(linkedBucket?.diseaseCode || '');
      if (linkedTab === 'standards' || linkedTab === 'suspected' || linkedTab === 'differential') {
        setActiveTab(linkedTab);
      } else if (linkedTab && categoryConfigs.some((c) => c.category === linkedTab)) {
        setActiveTab(linkedTab);
      } else if (linkedTab === 'rules') {
        setActiveTab(linkedBucket?.suspectedRules.length ? 'suspected' : linkedBucket?.differentialRules.length ? 'differential' : 'standards');
      } else {
        setActiveTab(linkedBucket?.suspectedRules.length ? 'suspected' : linkedBucket?.differentialRules.length ? 'differential' : 'standards');
      }
    } else if (diseaseBuckets.length === 0) {
      setSelectedDiseaseCode('');
    } else if (!diseaseBuckets.some((b) => b.diseaseCode === selectedDiseaseCode)) {
      selectDisease(diseaseBuckets[0]);
    }
  }, [diseaseBuckets, linkedBucket, linkedCode, linkedDisease, linkedTab, categoryConfigs, selectedDiseaseCode, selectDisease]);

  const currentDisease = useMemo(
    () => diseaseBuckets.find((b) => b.diseaseCode === selectedDiseaseCode) || null,
    [diseaseBuckets, selectedDiseaseCode],
  );

  // 按当前选中病种刷新「规则证据」统计口径，避免混算全库其他病种数量
  useEffect(() => {
    if (!selectedDiseaseCode) return;
    let cancelled = false;
    listRuleCategoryConfigs(selectedDiseaseCode)
      .then((configs) => {
        if (!cancelled && configs.length) {
          setCategoryConfigs(configs);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [selectedDiseaseCode, rules.length, standards.length]);

  const detailRule = useMemo(
    () => (detailRuleId ? rules.find((r) => r.id === detailRuleId) || null : null),
    [detailRuleId, rules],
  );

  // ── 业务操作 ────────────────────────────────────────────────────────

  const handleRegenerate = async (diseaseCode?: string) => {
    setGenerating(true);
    try {
      const cat: RuleCategory | undefined = activeTab === 'differential' ? 'differential' : activeTab === 'suspected' ? 'suspected' : undefined;
      const stats = await generateRuleDrafts(
        diseaseCode || cat ? { disease_code: diseaseCode, rule_category: cat } : undefined,
      );
      message.success(
        `生成完成：新增单项标准 ${stats.standards_created ?? 0} 条，新增规则 ${stats.created ?? 0} 条`,
      );
      await loadAll();
    } catch (e) {
      message.error('生成规则失败：' + errDetail(e));
    } finally {
      setGenerating(false);
    }
  };

  const handleSync = async (diseaseCode?: string) => {
    setSyncing(true);
    try {
      const [stdRes, ruleRes] = await Promise.all([
        syncStandardsToBusiness(diseaseCode ? { disease_code: diseaseCode } : {}),
        syncRulesToBusiness(diseaseCode ? { disease_code: diseaseCode } : {}),
      ]);
      const allFailed = [...(stdRes.failed || []), ...(ruleRes.failed || [])];
      const skippedStd = stdRes.skipped_locked || 0;
      const skippedRule = ruleRes.skipped_locked || 0;
      if (allFailed.length > 0) {
        Modal.warning({
          title: '部分规则同步失败',
          content: allFailed.slice(0, 5).map((f) => `${f.id}：${f.reason}`).join('；'),
        });
      } else {
        const skipHint =
          skippedStd > 0 || skippedRule > 0
            ? `（已按业务库为准跳过业务已改项：标准 ${skippedStd} 条、规则 ${skippedRule} 条）`
            : '';
        message.success(
          `业务库写入完成，CDSS 消费待核实。单项标准新增 ${stdRes.inserted || 0} / 更新 ${stdRes.updated || 0}，规则新增 ${ruleRes.inserted || 0} / 更新 ${ruleRes.updated || 0}${skipHint}`,
        );
      }
    } catch (e) {
      message.error('同步失败：' + errDetail(e));
    } finally {
      setSyncing(false);
    }
  };

  const { openEditStandard, openEditRule, openCreateRule, dialogs } = useRuleReviewEditors(loadAll, categoryConfigs);

  const openEditStandardById = (standardId?: string | null) => {
    if (!standardId) return;
    const found = standards.find((s) => s.id === standardId);
    if (found) openEditStandard(found);
  };

  const handleApproveRule = async (rule: GeneratedRule) => {
    try {
      await approveGeneratedRule(rule.id);
      message.success('已审核通过');
      await loadAll();
    } catch (e) {
      message.error(errDetail(e));
    }
  };

  const handleRejectRule = (rule: GeneratedRule) => {
    Modal.confirm({
      title: '确认不采用这条规则？',
      content: '确认后该规则将从列表移除，不会同步到 CDSS（不影响单项指标标准）。',
      okText: '确认不采用',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        await rejectGeneratedRule(rule.id, '人工不采用');
        if (detailRuleId === rule.id) setDetailRuleId(null);
        message.success('已移除该规则');
        await loadAll();
      },
    });
  };

  const totalPendingAll = useMemo(
    () => diseaseBuckets.reduce((sum, b) => sum + b.pendingCount, 0),
    [diseaseBuckets],
  );

  const pendingStdCount = useMemo(
    () => (currentDisease?.standards || []).filter((s) => s.status === 'pending' || s.status === 'stale').length,
    [currentDisease],
  );

  const suspectedColumns = useMemo<TableColumnType<GeneratedRule>[]>(
    () => buildRuleColumns({ setDetailRuleId, handleApproveRule, openEditRule, loadAll }),
    [loadAll, openEditRule],
  );

  const differentialColumns = useMemo<TableColumnType<GeneratedRule>[]>(
    () => buildDifferentialRuleColumns({ setDetailRuleId, handleApproveRule, openEditRule, loadAll }),
    [loadAll, openEditRule],
  );

  const stdColumns = useMemo<TableColumnType<BasisStandard>[]>(
    () => buildStdColumns({ openEditStandard, loadAll }),
    [loadAll, openEditStandard],
  );

  const effectiveCategories = useMemo(
    () => (categoryConfigs.length > 0 ? categoryConfigs : (FALLBACK_CATEGORY_TABS as unknown as RuleCategoryConfig[])),
    [categoryConfigs],
  );

  const activeCategoryConfig = useMemo(
    () => effectiveCategories.find((c) => c.category === activeTab),
    [effectiveCategories, activeTab],
  );

  const activeCategoryRules = useMemo(() => {
    if (!currentDisease || activeTab === 'standards') return [];
    return currentDisease.rulesByCategory[activeTab] || [];
  }, [currentDisease, activeTab]);

  const pendingActiveRuleCount = useMemo(
    () => activeCategoryRules.filter((r) => r.status === 'pending' || r.status === 'stale').length,
    [activeCategoryRules],
  );

  const isStandardsTab = activeTab === 'standards';
  const canAutoGenerateCurrentTab = activeTab === 'suspected' || activeTab === 'differential';

  const handleBatchApproveStandards = async (diseaseCode: string) => {
    setBatchApprovingStd(true);
    try {
      const res = await batchApproveBasisStandards({ disease_code: diseaseCode });
      if (res.blocked?.length) {
        message.warning(`通过 ${res.approved} 条，拦截 ${res.blocked.length} 条。${res.blocked[0].reason}`);
      } else {
        message.success(`已通过 ${res.approved} 条`);
      }
      await loadAll();
    } catch (e) {
      message.error('批量审核失败：' + errDetail(e));
    } finally {
      setBatchApprovingStd(false);
    }
  };

  return (
    <div className="rule-workspace">
      <DiseaseSidebar
        loading={loading}
        syncing={syncing}
        searchText={searchText}
        setSearchText={setSearchText}
        onlyPending={onlyPending}
        setOnlyPending={setOnlyPending}
        diseaseBuckets={diseaseBuckets}
        filteredBuckets={filteredBuckets}
        totalPendingAll={totalPendingAll}
        selectedDiseaseCode={selectedDiseaseCode}
        onSelectDisease={selectDisease}
        onClearLinked={() => {
          const params = new URLSearchParams(searchParams);
          params.delete('disease_code');
          params.delete('disease');
          params.delete('tab');
          setSearchParams(params, { replace: true });
        }}
        loadAll={loadAll}
        handleSync={handleSync}
        linkedActive={Boolean(linkedCode || linkedDisease)}
      />

      <div
        style={{
          flex: 1,
          minWidth: 0,
          background: '#fff',
          borderRadius: 8,
          boxShadow: '0 1px 4px rgba(0,0,0,0.05)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        {!currentDisease ? (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <Empty description={linkedCode || linkedDisease
              ? loading ? '正在加载该病种的规则和标准' : '该病种暂无规则或标准'
              : '文档在「文档管理」完成图谱抽取后，会自动生成疾病诊断规则供您审核'}>
              {!linkedCode && !linkedDisease && (
                <Button type="primary" loading={generating} onClick={() => void handleRegenerate()}>
                  根据已抽取图谱生成规则
                </Button>
              )}
            </Empty>
          </div>
        ) : (
          <>
            <div
              style={{
                padding: '10px 14px',
                borderBottom: '1px solid #f0f0f0',
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
              }}
            >
              <Space className="rule-tabs" size={10} align="center" wrap>
                <Typography.Title level={4} style={{ margin: 0 }}>
                  {currentDisease.diseaseName}
                </Typography.Title>
                <Segmented
                  value={activeTab}
                  onChange={(v) => setActiveTab(v as WorkbenchTab)}
                  options={[
                    ...effectiveCategories.map((c) => ({
                      value: c.category,
                      icon:
                        c.category === 'suspected' ? (
                          <ApartmentOutlined />
                        ) : c.category === 'differential' ? (
                          <BranchesOutlined />
                        ) : (
                          <TagsOutlined />
                        ),
                      label: `${c.display_name} (${(currentDisease.rulesByCategory[c.category] || []).length})`,
                    })),
                    {
                      value: 'standards',
                      icon: <ExperimentOutlined />,
                      label: (
                        <Tooltip
                          title={`按当前疾病累计统计，包含待审核和历史批次。共 ${currentDisease.standards.length} 条标准，覆盖 ${new Set(currentDisease.standards.map((s) => s.item_code || s.item_name)).size} 项指标。`}
                        >
                          单项指标标准 ({currentDisease.standards.length})
                        </Tooltip>
                      ),
                    },
                  ]}
                />
              </Space>

              <Space size={8} wrap style={{ marginLeft: 'auto', justifyContent: 'flex-end' }}>
                {isStandardsTab ? (
                  pendingStdCount > 0 && (
                    <Button
                      icon={<CheckOutlined />}
                      loading={batchApprovingStd}
                      onClick={() => void handleBatchApproveStandards(currentDisease.diseaseCode)}
                    >
                      批量审核通过 ({pendingStdCount})
                    </Button>
                  )
                ) : canAutoGenerateCurrentTab ? (
                  <Popconfirm
                    title={`重新根据图谱生成该疾病的${activeTab === 'differential' ? '鉴别诊断规则' : '疑似疾病规则'}？`}
                    description="您手工修改并审核通过的内容会被保留，不会被覆盖。"
                    okText="重新生成"
                    cancelText="取消"
                    onConfirm={() => void handleRegenerate(currentDisease.diseaseCode)}
                  >
                    <Button icon={<ReloadOutlined />} loading={generating}>
                      重新生成规则
                    </Button>
                  </Popconfirm>
                ) : (
                  <Tooltip title="自定义分类请直接点击「新增规则」手工添加，当前仅疑似/鉴别支持从图谱自动起草">
                    <Button icon={<ReloadOutlined />} disabled>
                      重新生成规则
                    </Button>
                  </Tooltip>
                )}
                {['I42.200','I42.200x002'].includes(currentDisease.diseaseCode) && (
                  <>
                    <Button type="primary" ghost onClick={() => navigate('/rules/hcm-golden')}>
                      HCM 15条黄金规则 & SCD计算台
                    </Button>
                    <Button onClick={() => navigate('/hcm-lab?page=publish&mode=rules&code=' + encodeURIComponent(currentDisease.diseaseCode))}>
                      预研 · HCM 规则演练
                    </Button>
                  </>
                )}
                <Popconfirm
                  title={`将「${currentDisease.diseaseName}」已通过的单项标准和各类规则写入 CDSS 业务库？`}
                  description="真实写入，可能停用范围内已移除的平台数据。运行状态需另行验证。"
                  okText="确定同步"
                  cancelText="取消"
                  onConfirm={() => void handleSync(currentDisease.diseaseCode)}
                >
                  <Button type="primary" icon={<CloudUploadOutlined />} loading={syncing}>
                    同步到 CDSS
                  </Button>
                </Popconfirm>
              </Space>
            </div>

            {isStandardsTab ? (
              <StandardsTab
                currentDisease={currentDisease}
                stdColumns={stdColumns}
              />
            ) : (
              <RulesTab
                ruleCategory={activeTab}
                categoryConfig={activeCategoryConfig}
                currentDisease={currentDisease}
                rules={activeCategoryRules}
                ruleColumns={
                  activeCategoryConfig?.rule_template === 'differential' || activeTab === 'differential'
                    ? differentialColumns
                    : suspectedColumns
                }
                pendingRuleCount={pendingActiveRuleCount}
                loadAll={loadAll}
                setActiveTab={setActiveTab}
                onManageCategoryConfig={() => navigate(`/rules/categories?category=${encodeURIComponent(activeTab)}`)}
                onCreateRule={() =>
                  openCreateRule(
                    currentDisease.diseaseCode,
                    currentDisease.diseaseName,
                    activeTab,
                  )
                }
              />
            )}
          </>
        )}
      </div>

      <RuleDetailDrawer
        detailRule={detailRule}
        onClose={() => setDetailRuleId(null)}
        handleApproveRule={handleApproveRule}
        handleRejectRule={handleRejectRule}
        openEditRule={openEditRule}
        openEditStandardById={openEditStandardById}
      />

      {dialogs}
    </div>
  );
}
