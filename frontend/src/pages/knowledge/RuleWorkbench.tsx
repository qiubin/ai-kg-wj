import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ApartmentOutlined, CloudUploadOutlined, ExperimentOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Empty, Form, Modal, Popconfirm, Segmented, Space, Typography, message } from 'antd';
import type { TableColumnType } from 'antd';
import {
  BasisStandard,
  DiseaseRuleCandidate,
  GeneratedRule,
  StandardJudgment,
  approveGeneratedRule,
  generateRuleDrafts,
  listBasisStandards,
  listDiseaseRuleCandidates,
  listGeneratedRules,
  rejectGeneratedRule,
  syncRulesToBusiness,
  syncStandardsToBusiness,
  updateGeneratedRule,
  updateStandardJudgment,
} from '../../api/knowledge';
import { DiseaseSidebar } from './ruleWorkbench/DiseaseSidebar';
import { RuleDetailDrawer } from './ruleWorkbench/RuleDetailDrawer';
import { RuleEditModal } from './ruleWorkbench/RuleEditModal';
import { RulesTab } from './ruleWorkbench/RulesTab';
import { StandardEditModal } from './ruleWorkbench/StandardEditModal';
import { StandardsTab } from './ruleWorkbench/StandardsTab';
import { buildRuleColumns } from './ruleWorkbench/ruleColumns';
import { buildStdColumns } from './ruleWorkbench/stdColumns';
import { DiseaseBucket, JudgmentFormValues, errDetail } from './ruleWorkbench/shared';

export default function RuleWorkbench() {
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedCode = searchParams.get('disease_code');
  const linkedDisease = searchParams.get('disease');
  const linkedTab = searchParams.get('tab');
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [syncing, setSyncing] = useState(false);

  const [rules, setRules] = useState<GeneratedRule[]>([]);
  const [standards, setStandards] = useState<BasisStandard[]>([]);

  // 左侧疾病导航
  const [searchText, setSearchText] = useState('');
  const [onlyPending, setOnlyPending] = useState<'all' | 'pending'>('all');
  const [selectedDiseaseCode, setSelectedDiseaseCode] = useState<string>('');

  // 右侧主列表页签：组合规则列表 | 单项指标标准列表
  const [activeTab, setActiveTab] = useState<'rules' | 'standards'>('rules');

  // 详情抽屉（点击列表「详情/图形」打开，内含流程图 + 原文依据 + 交互模拟）
  const [detailRuleId, setDetailRuleId] = useState<string | null>(null);

  // 修改单项标准弹窗
  const [editingStd, setEditingStd] = useState<BasisStandard | null>(null);
  const [stdForm] = Form.useForm<JudgmentFormValues>();
  const [stdSaving, setStdSaving] = useState(false);

  // 修改组合规则弹窗
  const [editingRule, setEditingRule] = useState<GeneratedRule | null>(null);
  const [candidates, setCandidates] = useState<DiseaseRuleCandidate[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [pickedEdges, setPickedEdges] = useState<string[]>([]);
  const [ruleMinHit, setRuleMinHit] = useState<number>(2);
  const [ruleReason, setRuleReason] = useState<string>('');
  const [ruleSaving, setRuleSaving] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [rulePage, stdPage, linkedRules, linkedStandards] = await Promise.all([
        listGeneratedRules({ page: 1, page_size: 500 }),
        listBasisStandards({ page: 1, page_size: 1000 }),
        linkedCode ? listGeneratedRules({ disease_code: linkedCode, page_size: 500 }) : null,
        linkedCode ? listBasisStandards({ disease_code: linkedCode, page_size: 1000 }) : null,
      ]);
      setRules([...new Map([...rulePage.items, ...(linkedRules?.items || [])].map(item => [item.id, item])).values()]);
      setStandards([...new Map([...stdPage.items, ...(linkedStandards?.items || [])].map(item => [item.id, item])).values()]);
    } catch (e) {
      message.error('加载数据失败：' + errDetail(e));
    } finally {
      setLoading(false);
    }
  }, [linkedCode]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // 汇总全部疾病（包含只有单项指标、没有组合规则的疾病）
  const diseaseBuckets = useMemo<DiseaseBucket[]>(() => {
    const map = new Map<string, DiseaseBucket>();
    const ensure = (code: string, name: string) => {
      let b = map.get(code);
      if (!b) {
        b = { diseaseCode: code, diseaseName: name || code, rules: [], standards: [], pendingCount: 0 };
        map.set(code, b);
      }
      return b;
    };

    for (const s of standards) {
      if (s.status === 'rejected') continue;
      const b = ensure(s.disease_code, s.disease_name);
      b.standards.push(s);
      if (s.status === 'pending' || s.status === 'stale') b.pendingCount += 1;
    }
    for (const r of rules) {
      if (r.status === 'rejected') continue;
      const b = ensure(r.disease_code, r.disease_name);
      b.rules.push(r);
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
    // 有组合规则默认看「组合规则列表」，没有组合规则自动看「单项指标标准列表」
    setActiveTab(bucket.rules.length > 0 ? 'rules' : 'standards');
  }, []);

  const linkedBucket = linkedCode || linkedDisease
    ? diseaseBuckets.find(b => linkedCode
      ? b.diseaseCode === linkedCode
      : b.diseaseCode === linkedDisease || b.diseaseName === linkedDisease)
    : undefined;
  useEffect(() => {
    if (linkedCode || linkedDisease) {
      setSelectedDiseaseCode(linkedBucket?.diseaseCode || '');
      setActiveTab(linkedTab === 'standards' || linkedTab === 'rules'
        ? linkedTab
        : linkedBucket?.rules.length ? 'rules' : 'standards');
    } else if (diseaseBuckets.length === 0) {
      setSelectedDiseaseCode('');
    } else if (!diseaseBuckets.some(b => b.diseaseCode === selectedDiseaseCode)) {
      selectDisease(diseaseBuckets[0]);
    }
  }, [diseaseBuckets, linkedBucket, linkedCode, linkedDisease, linkedTab, selectedDiseaseCode, selectDisease]);

  const currentDisease = useMemo(
    () => diseaseBuckets.find((b) => b.diseaseCode === selectedDiseaseCode) || null,
    [diseaseBuckets, selectedDiseaseCode],
  );

  // 当前在详情抽屉中打开的规则（实时关联最新数据）
  const detailRule = useMemo(
    () => (detailRuleId ? rules.find((r) => r.id === detailRuleId) || null : null),
    [detailRuleId, rules],
  );

  // ── 业务操作 ────────────────────────────────────────────────────────

  const handleRegenerate = async (diseaseCode?: string) => {
    setGenerating(true);
    try {
      const stats = await generateRuleDrafts(diseaseCode ? { disease_code: diseaseCode } : undefined);
      message.success(
        `生成完成：新增单项标准 ${stats.standards_created ?? 0} 条，新增组合规则 ${stats.created ?? 0} 条`,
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
      if (allFailed.length > 0) {
        Modal.warning({
          title: '部分规则同步失败',
          content: allFailed.slice(0, 5).map((f) => `${f.id}：${f.reason}`).join('；'),
        });
      } else {
        message.success(
          `同步成功：已发布 ${stdRes.total} 条单项指标标准、${ruleRes.total} 条组合规则到 CDSS`,
        );
      }
    } catch (e) {
      message.error('同步失败：' + errDetail(e));
    } finally {
      setSyncing(false);
    }
  };

  const openEditStandardById = (standardId?: string | null) => {
    if (!standardId) return;
    const found = standards.find((s) => s.id === standardId);
    if (found) openEditStandard(found);
  };

  const openEditStandard = (s: BasisStandard) => {
    setEditingStd(s);
    const j = s.judgment;
    stdForm.setFieldsValue({
      kind: j.kind,
      direction: j.direction || 'HIGH',
      percentile: j.percentile ?? 99,
      multiplier: j.multiplier ?? 3,
      operator: j.operator || '>',
      value: j.value,
      unit: j.unit || '',
      reference_range: s.reference_range || '',
    });
  };

  const submitStandardEdit = async () => {
    if (!editingStd) return;
    const values = await stdForm.validateFields();
    const judgment: StandardJudgment = { kind: values.kind };
    if (values.kind === 'direction') judgment.direction = values.direction;
    if (values.kind === 'percentile') judgment.percentile = values.percentile;
    if (values.kind === 'uln_multiplier') judgment.multiplier = values.multiplier;
    if (values.kind === 'absolute') {
      judgment.operator = values.operator;
      judgment.value = values.value;
      judgment.unit = values.unit?.trim() || undefined;
    }
    setStdSaving(true);
    try {
      await updateStandardJudgment(editingStd.id, judgment, true, values.reference_range ?? '');
      message.success('修改成功并已通过审核');
      setEditingStd(null);
      await loadAll();
    } catch (e) {
      message.error(errDetail(e) || '保存失败');
    } finally {
      setStdSaving(false);
    }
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
      title: '确认不采用这条组合规则？',
      content: '确认后该组合将从列表移除，不会同步到 CDSS（不影响单项指标标准）。',
      okText: '确认不采用',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        await rejectGeneratedRule(rule.id, '人工不采用');
        if (detailRuleId === rule.id) setDetailRuleId(null);
        message.success('已移除该组合规则');
        await loadAll();
      },
    });
  };

  const openEditRule = async (rule: GeneratedRule) => {
    setEditingRule(rule);
    setCandidatesLoading(true);
    try {
      const list = await listDiseaseRuleCandidates(rule.disease_code);
      setCandidates(list);
      const leaves = rule.condition.leaves || [];
      setPickedEdges(leaves.map((l) => String(l.edge_id || '')).filter(Boolean));
      setRuleMinHit(rule.min_hit || 2);
      setRuleReason(rule.llm_reason || '');
    } catch (e) {
      message.error('加载指标列表失败：' + errDetail(e));
    } finally {
      setCandidatesLoading(false);
    }
  };

  const submitRuleEdit = async () => {
    if (!editingRule) return;
    if (pickedEdges.length < 2) {
      message.warning('组合规则至少需要勾选 2 个指标');
      return;
    }
    setRuleSaving(true);
    try {
      await updateGeneratedRule(editingRule.id, {
        disease_code: editingRule.disease_code,
        disease_name: editingRule.disease_name,
        leaves: pickedEdges.map((eid, idx) => ({ edge_id: eid, group_no: idx + 1 })),
        logic_mode: 'k_of_n',
        min_hit: Math.min(ruleMinHit, pickedEdges.length),
        llm_reason: ruleReason,
        approve: true,
      });
      message.success('规则修改已保存并通过审核');
      setEditingRule(null);
      await loadAll();
    } catch (e) {
      message.error(errDetail(e) || '保存失败');
    } finally {
      setRuleSaving(false);
    }
  };

  const totalPendingAll = useMemo(
    () => diseaseBuckets.reduce((sum, b) => sum + b.pendingCount, 0),
    [diseaseBuckets],
  );

  const pendingStdCount = useMemo(
    () => (currentDisease?.standards || []).filter((s) => s.status === 'pending' || s.status === 'stale').length,
    [currentDisease],
  );

  const pendingRuleCount = useMemo(
    () => (currentDisease?.rules || []).filter((r) => r.status === 'pending' || r.status === 'stale').length,
    [currentDisease],
  );

  // ── 表格 1：组合规则列表 ──────────────────────────────────────────
  const ruleColumns = useMemo<TableColumnType<GeneratedRule>[]>(
    () => buildRuleColumns({ setDetailRuleId, handleApproveRule, openEditRule, loadAll }),
    [loadAll],
  );

  // ── 表格 2：单项指标标准列表 ──────────────────────────────────────
  const stdColumns = useMemo<TableColumnType<BasisStandard>[]>(
    () => buildStdColumns({ openEditStandard, loadAll }),
    [loadAll],
  );

  return (
    <div style={{ display: 'flex', gap: 12, height: 'calc(100vh - 32px)', overflow: 'hidden' }}>
      {/* ── 左侧：简洁的疾病列表（240px） ── */}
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

      {/* ── 右侧主区域：规整直观的标准列表（点击「图形详情」看流程图与试算） ── */}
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
            {/* 顶部：疾病名称 + 列表切换 + 重新生成 / 同步 */}
            <div
              style={{
                padding: '14px 20px',
                borderBottom: '1px solid #f0f0f0',
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 12,
              }}
            >
              <Space size={14} align="center">
                <Typography.Title level={4} style={{ margin: 0 }}>
                  {currentDisease.diseaseName}
                </Typography.Title>
                <Segmented
                  value={activeTab}
                  onChange={(v) => setActiveTab(v as 'rules' | 'standards')}
                  options={[
                    {
                      value: 'rules',
                      icon: <ApartmentOutlined />,
                      label: `组合规则 (${currentDisease.rules.length})`,
                    },
                    {
                      value: 'standards',
                      icon: <ExperimentOutlined />,
                      label: `单项指标标准 (${currentDisease.standards.length})`,
                    },
                  ]}
                />
              </Space>

              <Space size={8}>
                <Popconfirm
                  title="重新根据指南生成该疾病的规则？"
                  description="您手工修改并审核通过的内容会被保留，不会被覆盖。"
                  okText="重新生成"
                  cancelText="取消"
                  onConfirm={() => void handleRegenerate(currentDisease.diseaseCode)}
                >
                  <Button icon={<ReloadOutlined />} loading={generating}>
                    重新生成规则
                  </Button>
                </Popconfirm>
                <Popconfirm
                  title={`将「${currentDisease.diseaseName}」已通过的规则同步到 CDSS？`}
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

            {/* 主体列表区 */}
            {activeTab === 'rules' ? (
              <RulesTab
                currentDisease={currentDisease}
                ruleColumns={ruleColumns}
                pendingRuleCount={pendingRuleCount}
                loadAll={loadAll}
                setActiveTab={setActiveTab}
              />
            ) : (
              <StandardsTab
                currentDisease={currentDisease}
                stdColumns={stdColumns}
                pendingStdCount={pendingStdCount}
                loadAll={loadAll}
              />
            )}
          </>
        )}
      </div>

      {/* ── 详情抽屉：点击列表「图形详情」打开（内含规则逻辑图形 + 原文出处 + 模拟数据测试） ── */}
      <RuleDetailDrawer
        detailRule={detailRule}
        onClose={() => setDetailRuleId(null)}
        handleApproveRule={handleApproveRule}
        handleRejectRule={handleRejectRule}
        openEditRule={openEditRule}
        openEditStandardById={openEditStandardById}
      />

      {/* ── 弹窗 1：修改单项指标异常标准（全大白话） ── */}
      <StandardEditModal
        editingStd={editingStd}
        stdForm={stdForm}
        stdSaving={stdSaving}
        setEditingStd={setEditingStd}
        submitStandardEdit={submitStandardEdit}
      />

      {/* ── 弹窗 2：修改已有组合规则 ── */}
      <RuleEditModal
        editingRuleDiseaseName={editingRule?.disease_name}
        candidatesLoading={candidatesLoading}
        candidates={candidates}
        pickedEdges={pickedEdges}
        setPickedEdges={setPickedEdges}
        ruleMinHit={ruleMinHit}
        setRuleMinHit={setRuleMinHit}
        ruleReason={ruleReason}
        setRuleReason={setRuleReason}
        ruleSaving={ruleSaving}
        open={Boolean(editingRule)}
        onCancel={() => setEditingRule(null)}
        onOk={() => void submitRuleEdit()}
      />
    </div>
  );
}
