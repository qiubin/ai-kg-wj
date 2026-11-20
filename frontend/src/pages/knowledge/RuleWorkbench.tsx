import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  ApartmentOutlined,
  CheckCircleFilled,
  CheckOutlined,
  CloseOutlined,
  CloudUploadOutlined,
  EditOutlined,
  ExperimentOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Col,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Segmented,
  Select,
  Slider,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  BasisStandard,
  DiseaseRuleCandidate,
  GeneratedRule,
  GeneratedRuleLeaf,
  JudgmentKind,
  StandardJudgment,
  approveBasisStandard,
  approveGeneratedRule,
  batchApproveBasisStandards,
  generateRuleDrafts,
  listBasisStandards,
  listDiseaseRuleCandidates,
  listGeneratedRules,
  rejectBasisStandard,
  rejectGeneratedRule,
  syncRulesToBusiness,
  syncStandardsToBusiness,
  updateGeneratedRule,
  updateStandardJudgment,
} from '../../api/knowledge';
import {
  SimLeafInput,
  buildPresetInputs,
  evaluateRule,
  isQuantitativeJudgment,
  leafKey,
  parseReferenceRange,
} from '../../utils/ruleEvaluator';

const STATUS_META: Record<string, { color: string; label: string }> = {
  pending: { color: 'gold', label: '待审核' },
  stale: { color: 'orange', label: '待重新确认' },
  active: { color: 'green', label: '已通过' },
  rejected: { color: 'default', label: '不采用' },
};

const KIND_META: Record<string, { color: string; label: string }> = {
  lab: { color: 'geekblue', label: '检验' },
  exam: { color: 'cyan', label: '检查' },
  symptom: { color: 'purple', label: '症状' },
};

/** 通俗直白的异常判断描述（去掉“口径/ULN”等晦涩词） */
function plainJudgmentText(j?: StandardJudgment, itemKind?: string): string {
  if (!j) return '异常 / 阳性';
  if (j.kind === 'direction') {
    const d = String(j.direction || 'POS').toUpperCase();
    if (itemKind === 'symptom') return d === 'NEG' ? '无此症状' : '有此症状';
    if (itemKind === 'exam') return d === 'NEG' ? '阴性' : '检查提示阳性';
    if (d === 'HIGH') return '高于正常上限（偏高 ↑）';
    if (d === 'LOW') return '低于正常下限（偏低 ↓）';
    if (d === 'POS') return '阳性（+）';
    if (d === 'NEG') return '阴性（-）';
    return d;
  }
  if (j.kind === 'uln_multiplier') {
    return `超过医院正常上限 ${j.multiplier ?? 2} 倍`;
  }
  if (j.kind === 'percentile') {
    return `高于正常上限（第 ${j.percentile ?? 99} 百分位）`;
  }
  if (j.kind === 'absolute') {
    const opMap: Record<string, string> = { '>': '大于', '>=': '大于等于', '<': '小于', '<=': '小于等于' };
    const opText = opMap[j.operator || '>'] || j.operator || '大于';
    const unit = j.unit ? ` ${j.unit}` : '';
    return `${opText} ${j.value}${unit}`;
  }
  return '异常';
}

/** 解释正常参考范围来源 */
function normalRangeExplain(j?: StandardJudgment, itemKind?: string): string {
  if (itemKind === 'symptom') return '从病历文本自动识别症状';
  if (itemKind === 'exam') return '从检查报告识别该阳性结论';
  if (j?.kind === 'absolute') return '指南固定数值标准（全国通用）';
  return '自动取各医院化验单自带正常范围，无需维护';
}

function errDetail(e: unknown): string {
  if (e && typeof e === 'object' && 'response' in e) {
    const resp = (e as { response?: { data?: { detail?: unknown } } }).response;
    const detail = resp?.data?.detail;
    if (typeof detail === 'string' && detail) return detail;
  }
  return e instanceof Error ? e.message : String(e);
}

interface DiseaseBucket {
  diseaseCode: string;
  diseaseName: string;
  rules: GeneratedRule[];
  standards: BasisStandard[];
  pendingCount: number;
}

interface JudgmentFormValues {
  kind: JudgmentKind;
  direction?: string;
  percentile?: number;
  multiplier?: number;
  operator?: string;
  value?: number;
  unit?: string;
  reference_range?: string;
}

interface WireItem {
  d: string;
  state: 'hit' | 'unknown' | 'miss';
}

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
  const [simInputs, setSimInputs] = useState<Record<string, SimLeafInput>>({});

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

  // 详情抽屉内图形连线测量 Refs
  const stageRef = useRef<HTMLDivElement | null>(null);
  const leafRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const gateRef = useRef<HTMLDivElement | null>(null);
  const targetRef = useRef<HTMLDivElement | null>(null);
  const [wires, setWires] = useState<WireItem[]>([]);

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

  useEffect(() => {
    if (!detailRule) {
      setSimInputs({});
      return;
    }
    setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'positive'));
  }, [detailRule?.id, detailRule?.updated_at]);

  const simEval = useMemo(() => {
    if (!detailRule) return null;
    return evaluateRule(detailRule, simInputs);
  }, [detailRule, simInputs]);

  // 详情抽屉内绘制左→中→右贝塞尔图形连线
  const recomputeWires = useCallback(() => {
    const stageEl = stageRef.current;
    const gateEl = gateRef.current;
    const targetEl = targetRef.current;
    if (!stageEl || !gateEl || !targetEl || !detailRule || !simEval) {
      setWires([]);
      return;
    }
    const sRect = stageEl.getBoundingClientRect();
    if (sRect.width === 0) return;

    const pt = (el: HTMLElement, side: 'left' | 'right') => {
      const r = el.getBoundingClientRect();
      return {
        x: (side === 'right' ? r.right : r.left) - sRect.left,
        y: r.top + r.height / 2 - sRect.top,
      };
    };

    const bezier = (a: { x: number; y: number }, b: { x: number; y: number }) => {
      const dx = Math.max(20, (b.x - a.x) * 0.5);
      return `M ${a.x} ${a.y} C ${a.x + dx} ${a.y}, ${b.x - dx} ${b.y}, ${b.x} ${b.y}`;
    };

    const gLeft = pt(gateEl, 'left');
    const gRight = pt(gateEl, 'right');
    const tLeft = pt(targetEl, 'left');
    const leaves = detailRule.condition.leaves || [];
    const next: WireItem[] = [];

    leaves.forEach((_, idx) => {
      const leafEl = leafRefs.current[idx];
      if (!leafEl) return;
      const from = pt(leafEl, 'right');
      const offset = (idx - (leaves.length - 1) / 2) * 8;
      const m = simEval.leafResults[idx]?.matched;
      next.push({
        d: bezier(from, { x: gLeft.x, y: gLeft.y + offset }),
        state: m === true ? 'hit' : m === null ? 'unknown' : 'miss',
      });
    });
    next.push({ d: bezier(gRight, tLeft), state: simEval.triggered ? 'hit' : 'miss' });
    setWires(next);
  }, [detailRule, simEval]);

  useLayoutEffect(() => {
    if (!detailRule) return;
    const timer = setTimeout(recomputeWires, 60);
    return () => clearTimeout(timer);
  }, [detailRule, simInputs, recomputeWires]);

  useEffect(() => {
    const stageEl = stageRef.current;
    if (!stageEl || !detailRule) return;
    const ro = new ResizeObserver(() => recomputeWires());
    ro.observe(stageEl);
    return () => ro.disconnect();
  }, [detailRule, recomputeWires]);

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

  const kindWatch = Form.useWatch('kind', stdForm);

  // ── 表格 1：组合规则列表 ──────────────────────────────────────────
  const ruleColumns = [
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
      width: 105,
      render: (st: string) => (
        <Tag color={STATUS_META[st]?.color || 'default'}>{STATUS_META[st]?.label || st}</Tag>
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

  // ── 表格 2：单项指标标准列表 ──────────────────────────────────────
  const stdColumns = [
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
      width: 100,
      render: (st: string) => (
        <Tag color={STATUS_META[st]?.color || 'default'}>{STATUS_META[st]?.label || st}</Tag>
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

  return (
    <div style={{ display: 'flex', gap: 12, height: 'calc(100vh - 32px)', overflow: 'hidden' }}>
      {/* ── 左侧：简洁的疾病列表（240px） ── */}
      <div
        style={{
          width: 240,
          flexShrink: 0,
          background: '#fff',
          borderRadius: 8,
          boxShadow: '0 1px 4px rgba(0,0,0,0.05)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        <div style={{ padding: '14px 12px 10px', borderBottom: '1px solid #f0f0f0' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
            <Typography.Text strong style={{ fontSize: 15 }}>
              疾病列表
            </Typography.Text>
            <Button type="text" size="small" icon={<ReloadOutlined />} onClick={() => void loadAll()} title="刷新" />
          </div>
          <Input.Search
            allowClear
            placeholder="搜索疾病名称"
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            style={{ marginBottom: 8 }}
          />
          <Segmented
            block
            size="small"
            value={onlyPending}
            onChange={(v) => setOnlyPending(v as 'all' | 'pending')}
            options={[
              { value: 'all', label: `全部 (${diseaseBuckets.length})` },
              { value: 'pending', label: `待审核 (${totalPendingAll})` },
            ]}
          />
        </div>

        <div style={{ flex: 1, overflowY: 'auto', padding: 8 }}>
          <Spin spinning={loading}>
            {filteredBuckets.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无疾病数据" style={{ marginTop: 40 }} />
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {filteredBuckets.map((b) => {
                  const selected = b.diseaseCode === selectedDiseaseCode;
                  return (
                    <div
                      key={b.diseaseCode}
                      onClick={() => {
                        if (linkedCode || linkedDisease) {
                          const params = new URLSearchParams(searchParams);
                          params.delete('disease_code');
                          params.delete('disease');
                          params.delete('tab');
                          setSearchParams(params, { replace: true });
                        }
                        selectDisease(b);
                      }}
                      style={{
                        padding: '10px 12px',
                        borderRadius: 6,
                        cursor: 'pointer',
                        background: selected ? '#ecfeff' : 'transparent',
                        border: selected ? '1px solid #0e7490' : '1px solid transparent',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                      }}
                    >
                      <Typography.Text
                        strong={selected}
                        ellipsis={{ tooltip: b.diseaseName }}
                        style={{ color: selected ? '#0e7490' : '#1f2937' }}
                      >
                        {b.diseaseName}
                      </Typography.Text>
                      {b.pendingCount > 0 ? (
                        <Badge count={b.pendingCount} style={{ backgroundColor: '#f59e0b' }} />
                      ) : (
                        <CheckCircleFilled style={{ color: '#16a34a', fontSize: 14, flexShrink: 0 }} />
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Spin>
        </div>

        <div style={{ padding: 12, borderTop: '1px solid #f0f0f0', background: '#fafafa' }}>
          <Popconfirm
            title="将所有「已通过」的规则同步到 CDSS？"
            description="同步后医生端疑似疾病推荐立即生效。"
            okText="立即同步"
            cancelText="取消"
            onConfirm={() => void handleSync()}
          >
            <Button type="primary" block icon={<CloudUploadOutlined />} loading={syncing}>
              全部同步到 CDSS
            </Button>
          </Popconfirm>
        </div>
      </div>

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
              <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '14px 20px', gap: 12 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
                  <Alert
                    type="info"
                    showIcon
                    style={{ flex: 1, padding: '6px 12px' }}
                    title="组合规则由系统根据「单项指标标准」自动挑选生成：满足组合时在 CDSS 中优先提示该疑似疾病。点击右侧「详情」可查看可视化逻辑图与模拟测试。"
                  />
                  {pendingRuleCount > 0 && (
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      onClick={async () => {
                        for (const r of currentDisease.rules) {
                          if (r.status === 'pending' || r.status === 'stale') {
                            await approveGeneratedRule(r.id);
                          }
                        }
                        message.success('本疾病待审组合规则已全部通过');
                        void loadAll();
                      }}
                    >
                      一键全部通过 ({pendingRuleCount})
                    </Button>
                  )}
                </div>

                {currentDisease.rules.length === 0 ? (
                  <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                    <Empty description="该疾病暂无多指标组合规则，仅使用「单项指标标准」独立判断">
                      <Button type="primary" onClick={() => setActiveTab('standards')}>
                        查看 {currentDisease.standards.length} 条单项指标标准
                      </Button>
                    </Empty>
                  </div>
                ) : (
                  <div style={{ flex: 1, minHeight: 0 }}>
                    <Table
                      className="fill-table"
                      rowKey="id"
                      size="middle"
                      columns={ruleColumns}
                      dataSource={currentDisease.rules}
                      scroll={{ y: 1 }}
                      pagination={{ pageSize: 12, showSizeChanger: false }}
                    />
                  </div>
                )}
              </div>
            ) : (
              <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '14px 20px', gap: 12 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
                  <Alert
                    type="info"
                    showIcon
                    style={{ flex: 1, padding: '6px 12px' }}
                    title="说明：检验项已在抽取时自动提供常规参考正常区间供审核与模拟参考；实际在医院线上运行时，CDSS 会优先使用患者化验单自带的本院参考区间进行比对。"
                  />
                  {pendingStdCount > 0 && (
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      onClick={async () => {
                        const res = await batchApproveBasisStandards({ disease_code: currentDisease.diseaseCode });
                        message.success(`已全部通过（共 ${res.approved} 条）`);
                        void loadAll();
                      }}
                    >
                      一键全部通过 ({pendingStdCount})
                    </Button>
                  )}
                </div>

                <div style={{ flex: 1, minHeight: 0 }}>
                  <Table
                    className="fill-table"
                    rowKey="id"
                    size="middle"
                    columns={stdColumns}
                    dataSource={currentDisease.standards}
                    scroll={{ y: 1 }}
                    pagination={{ pageSize: 15, showSizeChanger: false }}
                  />
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* ── 详情抽屉：点击列表「图形详情」打开（内含规则逻辑图形 + 原文出处 + 模拟数据测试） ── */}
      <Drawer
        title={
          detailRule ? (
            <Space size={10}>
              <span>组合规则图形详情 — {detailRule.disease_name}</span>
              <Tag color={STATUS_META[detailRule.status]?.color || 'default'}>
                {STATUS_META[detailRule.status]?.label || detailRule.status}
              </Tag>
            </Space>
          ) : (
            '规则详情'
          )
        }
        width={780}
        open={Boolean(detailRule)}
        onClose={() => setDetailRuleId(null)}
        extra={
          detailRule && (
            <Space>
              {(detailRule.status === 'pending' || detailRule.status === 'stale') && (
                <Button type="primary" icon={<CheckOutlined />} onClick={() => void handleApproveRule(detailRule)}>
                  审核通过
                </Button>
              )}
              <Button icon={<EditOutlined />} onClick={() => void openEditRule(detailRule)}>
                修改
              </Button>
              <Button danger onClick={() => handleRejectRule(detailRule)}>
                不采用
              </Button>
            </Space>
          )
        }
      >
        {detailRule && simEval && (
          <Space orientation="vertical" size={20} style={{ width: '100%' }}>
            {/* 第 1 块：可视化规则逻辑流图（左指标 → 中条件 → 右推荐疾病） */}
            <div>
              <Typography.Text strong style={{ fontSize: 14, display: 'block', marginBottom: 12 }}>
                一、规则逻辑图形（绿色虚线表示当前下方模拟数据已命中）
              </Typography.Text>

              <style>{`
                @keyframes drawerWireFlow { to { stroke-dashoffset: -20; } }
                .dwire-hit { stroke: #16a34a; stroke-width: 2.2; stroke-dasharray: 6 4; animation: drawerWireFlow 1.1s linear infinite; fill: none; }
                .dwire-unknown { stroke: #f59e0b; stroke-width: 2; stroke-dasharray: 4 4; fill: none; }
                .dwire-miss { stroke: #cbd5e1; stroke-width: 1.8; fill: none; }
              `}</style>

              <div
                style={{
                  padding: '20px 18px',
                  borderRadius: 12,
                  background: '#f8fafc',
                  border: '1px solid #e2e8f0',
                }}
              >
                <div
                  ref={stageRef}
                  style={{
                    position: 'relative',
                    display: 'grid',
                    gridTemplateColumns: '44% 20% 36%',
                    alignItems: 'center',
                  }}
                >
                  <svg
                    style={{
                      position: 'absolute',
                      inset: 0,
                      width: '100%',
                      height: '100%',
                      pointerEvents: 'none',
                      overflow: 'visible',
                      zIndex: 1,
                    }}
                  >
                    {wires.map((w, idx) => (
                      <path key={idx} d={w.d} className={`dwire-${w.state}`} />
                    ))}
                  </svg>

                  {/* 左：异常指标节点 */}
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10, position: 'relative', zIndex: 2, paddingRight: 14 }}>
                    {(detailRule.condition.leaves || []).map((leaf: GeneratedRuleLeaf, idx: number) => {
                      const km = KIND_META[leaf.item_kind || 'lab'] || KIND_META.lab;
                      const matched = simEval.leafResults[idx]?.matched;
                      return (
                        <div
                          key={leafKey(leaf, idx)}
                          ref={(el) => {
                            leafRefs.current[idx] = el;
                          }}
                          style={{
                            padding: '10px 12px',
                            borderRadius: 8,
                            background: '#fff',
                            border: `1.5px solid ${matched === true ? '#22c55e' : matched === null ? '#fbbf24' : '#cbd5e1'}`,
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                            <Space size={6}>
                              <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
                              <Typography.Text strong>{leaf.lab_name}</Typography.Text>
                            </Space>
                            {leaf.standard_id && (
                              <Typography.Link style={{ fontSize: 12 }} onClick={() => openEditStandardById(leaf.standard_id)}>
                                修改
                              </Typography.Link>
                            )}
                          </div>
                          <div style={{ marginTop: 4, fontSize: 12, color: '#0f766e', fontWeight: 600 }}>
                            {plainJudgmentText(leaf.judgment, leaf.item_kind)}
                          </div>
                          {leaf.reference_range && (
                            <div style={{ marginTop: 2, fontSize: 12, color: '#64748b' }}>
                              参考区间：{leaf.reference_range}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {/* 中：组合条件 */}
                  <div style={{ display: 'flex', justifyContent: 'center', position: 'relative', zIndex: 2, padding: '0 8px' }}>
                    <div
                      ref={gateRef}
                      style={{
                        padding: '12px 10px',
                        borderRadius: 10,
                        background: simEval.triggered ? '#dcfce7' : '#fff',
                        border: `1.5px solid ${simEval.triggered ? '#16a34a' : '#cbd5e1'}`,
                        textAlign: 'center',
                        width: '100%',
                      }}
                    >
                      <div style={{ fontSize: 12, color: '#64748b' }}>组合条件</div>
                      <div style={{ fontWeight: 700, fontSize: 13, color: '#0f172a', marginTop: 2 }}>
                        {detailRule.min_hit >= (detailRule.condition.leaves || []).length
                          ? '全部同时满足'
                          : `${(detailRule.condition.leaves || []).length} 项满足 ${detailRule.min_hit} 项`}
                      </div>
                    </div>
                  </div>

                  {/* 右：疑似疾病推荐结果 */}
                  <div style={{ position: 'relative', zIndex: 2, paddingLeft: 14 }}>
                    <div
                      ref={targetRef}
                      style={{
                        padding: '14px',
                        borderRadius: 10,
                        background: simEval.triggered ? '#f0fdf4' : '#fff',
                        border: `2px solid ${simEval.triggered ? '#16a34a' : '#cbd5e1'}`,
                      }}
                    >
                      <div style={{ fontSize: 12, color: '#64748b' }}>CDSS 推荐结果</div>
                      <div style={{ fontSize: 15, fontWeight: 700, color: '#0f172a', marginTop: 4 }}>
                        疑似：{detailRule.disease_name}
                      </div>
                      <div style={{ marginTop: 6 }}>
                        <Tag color={simEval.triggered ? 'success' : 'default'}>
                          {simEval.triggered ? '✓ 当前模拟已触发' : '当前模拟未触发'}
                        </Tag>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <Divider style={{ margin: '4px 0' }} />

            {/* 第 2 块：模拟患者数据验证（直白可调，取代旧版 JSON 代码块） */}
            <div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
                <Typography.Text strong style={{ fontSize: 14 }}>
                  二、模拟患者数据验证（拨动下方数值，观察上方图形是否触发）
                </Typography.Text>
                <Space size={6}>
                  <Button
                    size="small"
                    onClick={() => setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'positive'))}
                  >
                    填入达标示例
                  </Button>
                  <Button
                    size="small"
                    onClick={() => setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'negative'))}
                  >
                    填入未达标示例
                  </Button>
                </Space>
              </div>

              <Row gutter={[12, 12]}>
                {(detailRule.condition.leaves || []).map((leaf, idx) => {
                  const k = leafKey(leaf, idx);
                  const inp = simInputs[k] || { available: true, dir: 'POS', value: 1, refUpper: 1, unit: '', refText: '' };
                  const res = simEval.leafResults[idx];
                  const isQuant =
                    isQuantitativeJudgment(leaf.judgment) ||
                    Boolean(
                      leaf.item_kind === 'lab' &&
                        parseReferenceRange(leaf.reference_range) &&
                        (leaf.judgment?.direction === 'HIGH' || leaf.judgment?.direction === 'LOW'),
                    );
                  const baseMax =
                    leaf.judgment?.kind === 'absolute'
                      ? Number(leaf.judgment.value || 10) * 2
                      : leaf.judgment?.kind === 'uln_multiplier'
                      ? Number(inp.refUpper || 1) * (Number(leaf.judgment.multiplier || 2) + 2)
                      : Number(inp.refUpper || 1) * 3.5;
                  const sliderMax = Number(Math.max(0.1, baseMax).toPrecision(3));
                  const sliderStep = sliderMax <= 0.5 ? 0.005 : sliderMax <= 5 ? 0.05 : sliderMax <= 50 ? 0.5 : 1;
                  return (
                    <Col span={12} key={k}>
                      <div
                        style={{
                          padding: '10px 12px',
                          borderRadius: 8,
                          border: `1px solid ${res?.matched ? '#86efac' : '#e2e8f0'}`,
                          background: '#fff',
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
                          <Typography.Text strong>{leaf.lab_name}</Typography.Text>
                          <Switch
                            size="small"
                            checked={inp.available}
                            checkedChildren="已查"
                            unCheckedChildren="未查"
                            onChange={(c) => setSimInputs((p) => ({ ...p, [k]: { ...inp, available: c } }))}
                          />
                        </div>
                        {inp.available ? (
                          isQuant ? (
                            <>
                              <Slider
                                min={0}
                                max={sliderMax}
                                step={sliderStep}
                                value={inp.value}
                                onChange={(v) => setSimInputs((p) => ({ ...p, [k]: { ...inp, value: Number(v) } }))}
                                style={{ margin: '6px 0' }}
                              />
                              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                {res?.detail}
                              </Typography.Text>
                            </>
                          ) : (
                            <Segmented
                              size="small"
                              value={inp.dir}
                              onChange={(v) => setSimInputs((p) => ({ ...p, [k]: { ...inp, dir: String(v) } }))}
                              options={
                                leaf.judgment?.direction === 'HIGH' || leaf.judgment?.direction === 'LOW'
                                  ? [
                                      { value: 'HIGH', label: '偏高' },
                                      { value: 'NORMAL', label: '正常' },
                                      { value: 'LOW', label: '偏低' },
                                    ]
                                  : [
                                      { value: 'POS', label: '阳性' },
                                      { value: 'NEG', label: '阴性' },
                                    ]
                              }
                            />
                          )
                        ) : (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            模拟患者尚未做该项检查
                          </Typography.Text>
                        )}
                      </div>
                    </Col>
                  );
                })}
              </Row>
            </div>

            <Divider style={{ margin: '4px 0' }} />

            {/* 第 3 块：指南原文依据 */}
            <div>
              <Typography.Text strong style={{ fontSize: 14, display: 'block', marginBottom: 10 }}>
                三、指南原文依据
              </Typography.Text>
              {(detailRule.evidence_texts || []).length > 0 ? (
                detailRule.evidence_texts.map((txt, idx) => (
                  <Typography.Paragraph
                    key={idx}
                    style={{
                      background: '#fafafa',
                      border: '1px solid #f0f0f0',
                      borderRadius: 6,
                      padding: '10px 12px',
                      marginBottom: 8,
                    }}
                  >
                    “{txt}”
                  </Typography.Paragraph>
                ))
              ) : (
                <Typography.Text type="secondary">暂无原文记录</Typography.Text>
              )}
            </div>
          </Space>
        )}
      </Drawer>

      {/* ── 弹窗 1：修改单项指标异常标准（全大白话） ── */}
      <Modal
        title={editingStd ? `修改异常判断标准 — ${editingStd.item_name}` : ''}
        open={Boolean(editingStd)}
        onCancel={() => setEditingStd(null)}
        onOk={() => void submitStandardEdit()}
        confirmLoading={stdSaving}
        okText="保存并通过审核"
        cancelText="取消"
        destroyOnHidden
      >
        {editingStd && (
          <Form form={stdForm} layout="vertical">
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 16 }}
              title="指南原文描述"
              description={editingStd.evidence_text || '（无原文记录）'}
            />
            <Form.Item name="kind" label="满足什么条件算异常？" rules={[{ required: true }]}>
              <Select
                options={[
                  { value: 'direction', label: '按化验单/检查报告提示（偏高、偏低、阳性、阴性）' },
                  { value: 'uln_multiplier', label: '超过医院正常参考上限 N 倍（如：超过上限 3 倍）' },
                  { value: 'percentile', label: '高于正常上限百分位（如：心肌酶高于第 99 百分位）' },
                  { value: 'absolute', label: '大于或小于固定数值（如：大于 140 mmHg）' },
                ]}
              />
            </Form.Item>
            {kindWatch === 'direction' && (
              <Form.Item name="direction" label="异常方向" rules={[{ required: true }]}>
                <Select
                  options={[
                    { value: 'HIGH', label: '高于正常范围（偏高 ↑）' },
                    { value: 'LOW', label: '低于正常范围（偏低 ↓）' },
                    { value: 'POS', label: '阳性（+）' },
                    { value: 'NEG', label: '阴性（-）' },
                  ]}
                />
              </Form.Item>
            )}
            {kindWatch === 'uln_multiplier' && (
              <Form.Item name="multiplier" label="超过正常参考上限几倍？（2～10 倍）" rules={[{ required: true }]}>
                <InputNumber min={2} max={10} style={{ width: '100%' }} addonAfter="倍" />
              </Form.Item>
            )}
            {kindWatch === 'percentile' && (
              <Form.Item name="percentile" label="百分位（默认 99）" rules={[{ required: true }]}>
                <InputNumber min={50} max={99} style={{ width: '100%' }} addonAfter="百分位" />
              </Form.Item>
            )}
            {kindWatch === 'absolute' && (
              <Row gutter={12}>
                <Col span={8}>
                  <Form.Item name="operator" label="比较方式" rules={[{ required: true }]}>
                    <Select
                      options={[
                        { value: '>', label: '大于 (>)' },
                        { value: '>=', label: '大于等于 (≥)' },
                        { value: '<', label: '小于 (<)' },
                        { value: '<=', label: '小于等于 (≤)' },
                      ]}
                    />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item name="value" label="数值" rules={[{ required: true, message: '请输入数值' }]}>
                    <InputNumber min={0.0001} step={0.1} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item name="unit" label="单位">
                    <Input placeholder="如 mmol/L、mmHg" />
                  </Form.Item>
                </Col>
              </Row>
            )}
            {editingStd.item_kind === 'lab' && (
              <Form.Item
                name="reference_range"
                label="参考正常区间（供展示与模拟参考，线上优先取医院化验单）"
              >
                <Input placeholder="如：0-0.04 ng/mL、3.5-9.5 ×10^9/L" />
              </Form.Item>
            )}
          </Form>
        )}
      </Modal>

      {/* ── 弹窗 2：修改已有组合规则 ── */}
      <Modal
        title={editingRule ? `修改组合规则 — ${editingRule.disease_name}` : ''}
        width={580}
        open={Boolean(editingRule)}
        onCancel={() => setEditingRule(null)}
        onOk={() => void submitRuleEdit()}
        confirmLoading={ruleSaving}
        okText="保存并通过审核"
        cancelText="取消"
        destroyOnHidden
      >
        <Spin spinning={candidatesLoading}>
          <Space orientation="vertical" size={16} style={{ width: '100%' }}>
            <div>
              <Typography.Text strong>勾选参与组合的指标（来自本疾病已抽取的指标）：</Typography.Text>
              <div
                style={{
                  marginTop: 8,
                  maxHeight: 240,
                  overflowY: 'auto',
                  border: '1px solid #e5e7eb',
                  borderRadius: 8,
                  padding: '6px 10px',
                }}
              >
                {candidates.map((cand) => {
                  const checked = pickedEdges.includes(cand.edge_id);
                  const km = KIND_META[cand.item_kind] || KIND_META.lab;
                  return (
                    <div key={cand.edge_id} style={{ padding: '6px 0', borderBottom: '1px solid #f5f5f5' }}>
                      <Checkbox
                        checked={checked}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setPickedEdges((prev) => [...prev, cand.edge_id]);
                          } else {
                            setPickedEdges((prev) => prev.filter((id) => id !== cand.edge_id));
                          }
                        }}
                      >
                        <Space size={6}>
                          <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
                          <Typography.Text strong>{cand.item_name}</Typography.Text>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            （{plainJudgmentText(cand.judgment, cand.item_kind)}）
                          </Typography.Text>
                        </Space>
                      </Checkbox>
                    </div>
                  );
                })}
              </div>
            </div>

            <Row gutter={16} align="middle">
              <Col span={13}>
                <Typography.Text strong>已选 {pickedEdges.length} 项中，至少满足几项算触发？</Typography.Text>
              </Col>
              <Col span={11}>
                <InputNumber
                  min={2}
                  max={Math.max(2, pickedEdges.length)}
                  value={Math.min(ruleMinHit, Math.max(2, pickedEdges.length))}
                  onChange={(v) => setRuleMinHit(Number(v || 2))}
                  addonAfter="项"
                  style={{ width: '100%' }}
                />
              </Col>
            </Row>

            <div>
              <Typography.Text strong>规则说明（选填）：</Typography.Text>
              <Input
                style={{ marginTop: 6 }}
                value={ruleReason}
                onChange={(e) => setRuleReason(e.target.value)}
                placeholder="一句话说明为什么这几项组合提示该疾病"
              />
            </div>
          </Space>
        </Spin>
      </Modal>
    </div>
  );
}
