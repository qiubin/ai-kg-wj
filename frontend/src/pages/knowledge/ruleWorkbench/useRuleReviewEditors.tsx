import { Form, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import {
  createGeneratedRule,
  listDiseaseRuleCandidates,
  updateGeneratedRule,
  updateStandardJudgment,
  type BasisStandard,
  type DiseaseRuleCandidate,
  type GeneratedRule,
  type RuleCategory,
  type RuleCategoryConfig,
  type RuleLeafSaveInput,
  type StandardJudgment,
} from '../../../api/knowledge';
import { DifferentialRuleEditModal } from './DifferentialRuleEditModal';
import { RuleEditModal } from './RuleEditModal';
import { StandardEditModal } from './StandardEditModal';
import { candidateKey, errDetail, type JudgmentFormValues } from './shared';

interface CombinationEditorState {
  isCreate: boolean;
  ruleId?: string;
  ruleCategory: RuleCategory;
  categoryDisplayName?: string;
  minLeaves: number;
  diseaseCode: string;
  diseaseName: string;
}

interface DiffEditorState {
  isCreate: boolean;
  ruleId?: string;
  ruleCategory: RuleCategory;
  diseaseCode: string;
  diseaseName: string;
}

export function useRuleReviewEditors(
  onChanged: () => void | Promise<void>,
  categoryConfigs: RuleCategoryConfig[] = [],
) {
  const [editingStd, setEditingStd] = useState<BasisStandard | null>(null);
  const [stdForm] = Form.useForm<JudgmentFormValues>();
  const [stdSaving, setStdSaving] = useState(false);

  // Combination rule editor state (suspected or custom combination categories)
  const [susEditor, setSusEditor] = useState<CombinationEditorState | null>(null);
  const [candidates, setCandidates] = useState<DiseaseRuleCandidate[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [pickedEdges, setPickedEdges] = useState<string[]>([]);
  const [customLeaves, setCustomLeaves] = useState<RuleLeafSaveInput[]>([]);
  const [logicMode, setLogicMode] = useState<'k_of_n' | 'all_groups'>('k_of_n');
  const [groupMap, setGroupMap] = useState<Record<string, number>>({});
  const [tier, setTier] = useState<'confirm' | 'early'>('confirm');
  const [boostScore, setBoostScore] = useState(35);
  const [ruleMinHit, setRuleMinHit] = useState(2);
  const [ruleReason, setRuleReason] = useState('');
  const [editingRuleOriginalLeaves, setEditingRuleOriginalLeaves] = useState<GeneratedRule['condition']['leaves']>([]);
  const [ruleSaving, setRuleSaving] = useState(false);

  // Differential rule editor state
  const [diffEditor, setDiffEditor] = useState<DiffEditorState | null>(null);
  const [diffCandidates, setDiffCandidates] = useState<DiseaseRuleCandidate[]>([]);
  const [diffCandidatesLoading, setDiffCandidatesLoading] = useState(false);
  const [targetDiseaseName, setTargetDiseaseName] = useState('');
  const [targetDiseaseCode, setTargetDiseaseCode] = useState('');
  const [diffPriority, setDiffPriority] = useState<'MUST_RULE_OUT' | 'COMMON'>('COMMON');
  const [diffSummary, setDiffSummary] = useState('');
  const [diffLeaves, setDiffLeaves] = useState<RuleLeafSaveInput[]>([]);

  const resolveConfig = useCallback(
    (category: string) => categoryConfigs.find((c) => c.category === category),
    [categoryConfigs],
  );

  const openEditStandard = useCallback((standard: BasisStandard) => {
    const judgment = standard.judgment;
    stdForm.setFieldsValue({
      kind: judgment.kind,
      direction: judgment.direction || 'HIGH',
      percentile: judgment.percentile ?? 99,
      multiplier: judgment.multiplier ?? 3,
      operator: judgment.operator || '>',
      value: judgment.value,
      unit: judgment.unit || '',
      reference_range: standard.reference_range || '',
    });
    setEditingStd(standard);
  }, [stdForm]);

  const submitStandard = async () => {
    if (!editingStd || stdSaving) return;
    setStdSaving(true);
    try {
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
      await updateStandardJudgment(editingStd.id, judgment, true, values.reference_range ?? '');
      message.success('修改成功并已通过审核');
      setEditingStd(null);
      await onChanged();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(errDetail(err) || '保存失败');
    } finally {
      setStdSaving(false);
    }
  };

  const openEditRule = useCallback((rule: GeneratedRule) => {
    const ruleCat = String(rule.rule_category || 'suspected').toLowerCase();
    const cfg = resolveConfig(ruleCat);
    const isDiff =
      ruleCat === 'differential' ||
      rule.condition.logic_mode === 'differential' ||
      cfg?.rule_template === 'differential';
    if (isDiff) {
      setDiffCandidates([]);
      setDiffCandidatesLoading(true);
      setTargetDiseaseName(rule.target_disease_name || rule.condition.target_disease_name || '');
      setTargetDiseaseCode(rule.target_disease_code || rule.condition.target_disease_code || '');
      setDiffPriority((rule.priority || rule.condition.priority) === 'MUST_RULE_OUT' ? 'MUST_RULE_OUT' : 'COMMON');
      setDiffSummary(rule.diff_summary || '');
      setDiffLeaves(
        (rule.condition.leaves || []).map((lf) => ({
          edge_id: lf.edge_id || undefined,
          standard_id: lf.standard_id || undefined,
          leaf_role: lf.leaf_role || 'SUPPORT_TARGET',
          item_kind: lf.item_kind || 'exam',
          item_code: lf.lab_code,
          item_name: lf.lab_name,
          judgment: lf.judgment,
          evidence_text: lf.evidence_text,
          source_name: lf.source_name,
          source_phrase: lf.source_phrase,
        })),
      );
      setDiffEditor({
        isCreate: false,
        ruleId: rule.id,
        ruleCategory: ruleCat,
        diseaseCode: rule.disease_code,
        diseaseName: rule.disease_name,
      });
      return;
    }

    setCandidates([]);
    setCandidatesLoading(true);
    const leaves = rule.condition.leaves || [];
    const edgeBacked = leaves.filter((leaf) => Boolean(leaf.edge_id));
    const inlineLeaves = leaves.filter((leaf) => !leaf.edge_id);
    setEditingRuleOriginalLeaves(edgeBacked);
    setPickedEdges(edgeBacked.map(candidateKey));
    setCustomLeaves(
      inlineLeaves.map((lf, idx) => ({
        item_kind: lf.item_kind || 'lab',
        item_code: lf.lab_code,
        item_name: lf.lab_name,
        group_no: Number(lf.group_no || edgeBacked.length + idx + 1),
        judgment: lf.judgment || { kind: 'direction', direction: 'POS' },
        evidence_text: lf.evidence_text,
        source_name: lf.source_name,
      })),
    );
    const gMap: Record<string, number> = {};
    edgeBacked.forEach((leaf, i) => {
      if (leaf.edge_id) gMap[candidateKey(leaf)] = Number(leaf.group_no || i + 1);
    });
    setGroupMap(gMap);
    setLogicMode(rule.condition.logic_mode === 'all_groups' ? 'all_groups' : 'k_of_n');
    const ruleTier = rule.condition.tier === 'early' ? 'early' : 'confirm';
    setTier(ruleTier);
    setBoostScore(Number(rule.condition.boost_score ?? (ruleTier === 'early' ? 25 : 35)));
    const minL = Number(cfg?.constraints?.min_leaves ?? (ruleCat === 'suspected' ? 2 : 1));
    setRuleMinHit(rule.min_hit || minL);
    setRuleReason(rule.llm_reason || '');
    setSusEditor({
      isCreate: false,
      ruleId: rule.id,
      ruleCategory: ruleCat,
      categoryDisplayName: cfg?.display_name || (ruleCat === 'suspected' ? '疑似疾病规则' : ruleCat),
      minLeaves: minL,
      diseaseCode: rule.disease_code,
      diseaseName: rule.disease_name,
    });
  }, [resolveConfig]);

  const openCreateRule = useCallback((diseaseCode: string, diseaseName: string, category: RuleCategory) => {
    const cfg = resolveConfig(category);
    const isDiff = category === 'differential' || cfg?.rule_template === 'differential';
    if (isDiff) {
      setDiffCandidates([]);
      setDiffCandidatesLoading(true);
      setTargetDiseaseName('');
      setTargetDiseaseCode('');
      setDiffPriority('COMMON');
      setDiffSummary('');
      setDiffLeaves([]);
      setDiffEditor({ isCreate: true, ruleCategory: category, diseaseCode, diseaseName });
      return;
    }
    const minL = Number(cfg?.constraints?.min_leaves ?? (category === 'suspected' ? 2 : 1));
    const defaultConfirm = Number(cfg?.constraints?.default_tiers?.confirm ?? 35);
    setCandidates([]);
    setCandidatesLoading(true);
    setEditingRuleOriginalLeaves([]);
    setPickedEdges([]);
    setCustomLeaves([]);
    setGroupMap({});
    setLogicMode('k_of_n');
    setTier('confirm');
    setBoostScore(defaultConfirm);
    setRuleMinHit(minL);
    setRuleReason('');
    setSusEditor({
      isCreate: true,
      ruleCategory: category,
      categoryDisplayName: cfg?.display_name || (category === 'suspected' ? '疑似疾病规则' : category),
      minLeaves: minL,
      diseaseCode,
      diseaseName,
    });
  }, [resolveConfig]);

  useEffect(() => {
    if (!susEditor) return;
    let cancelled = false;
    listDiseaseRuleCandidates(susEditor.diseaseCode, susEditor.ruleCategory)
      .then((items) => {
        if (!cancelled) setCandidates(items);
      })
      .catch((err) => {
        if (!cancelled) message.error(`加载指标列表失败：${errDetail(err)}`);
      })
      .finally(() => {
        if (!cancelled) setCandidatesLoading(false);
      });
    return () => { cancelled = true; };
  }, [susEditor]);

  useEffect(() => {
    if (!diffEditor) return;
    let cancelled = false;
    listDiseaseRuleCandidates(diffEditor.diseaseCode, diffEditor.ruleCategory)
      .then((items) => {
        if (!cancelled) setDiffCandidates(items);
      })
      .catch((err) => {
        if (!cancelled) message.error(`加载候选依据失败：${errDetail(err)}`);
      })
      .finally(() => {
        if (!cancelled) setDiffCandidatesLoading(false);
      });
    return () => { cancelled = true; };
  }, [diffEditor]);

  const candidateMap = new Map(candidates.map((candidate) => [candidateKey(candidate), candidate]));
  const unavailableLeaves = candidatesLoading || !susEditor || susEditor.isCreate
    ? []
    : editingRuleOriginalLeaves.flatMap((leaf) => {
        const id = candidateKey(leaf);
        return leaf.edge_id && pickedEdges.includes(id) && !candidateMap.has(id)
          ? [{ id, name: leaf.lab_name || leaf.lab_code }]
          : [];
      });

  const submitSuspectedRule = async () => {
    const totalCount = pickedEdges.length + customLeaves.length;
    if (!susEditor || candidatesLoading || unavailableLeaves.length || ruleSaving) return;
    if (totalCount < susEditor.minLeaves || totalCount > 6) {
      message.warning(`${susEditor.categoryDisplayName || '规则'}需要包含 ${susEditor.minLeaves} 至 6 个条件`);
      return;
    }
    const picked = pickedEdges.map((id) => candidateMap.get(id));
    if (picked.some((item) => !item)) {
      message.warning('候选标准已变化，请重新选择');
      return;
    }
    if (new Set(picked.map((item) => item?.population_scope).filter(Boolean)).size > 1) {
      message.warning('所选标准适用人群不同，请分开建规则');
      return;
    }
    const pickedLeafInputs: RuleLeafSaveInput[] = picked.map((item, index) => ({
      edge_id: item?.edge_id,
      standard_id: item?.standard_id,
      group_no: logicMode === 'all_groups' ? Number(groupMap[pickedEdges[index]] || index + 1) : index + 1,
    }));
    const customLeafInputs: RuleLeafSaveInput[] = customLeaves.map((lf, idx) => ({
      ...lf,
      group_no: logicMode === 'all_groups' ? Number(lf.group_no || pickedEdges.length + idx + 1) : pickedEdges.length + idx + 1,
    }));
    const leaves = [...pickedLeafInputs, ...customLeafInputs];
    const distinctGroups = new Set(leaves.map((leaf) => leaf.group_no)).size;
    if (logicMode === 'all_groups' && distinctGroups < 2) {
      message.warning('分组与或规则至少需要包含 2 组不同组号');
      return;
    }
    setRuleSaving(true);
    try {
      const effectiveMode: 'k_of_n' | 'all_groups' | 'single' = leaves.length === 1 ? 'single' : logicMode;
      const effectiveMinHit =
        effectiveMode === 'single'
          ? 1
          : effectiveMode === 'all_groups'
          ? distinctGroups
          : Math.min(Math.max(susEditor.minLeaves, ruleMinHit), leaves.length);
      const payload = {
        disease_code: susEditor.diseaseCode,
        disease_name: susEditor.diseaseName,
        rule_category: susEditor.ruleCategory,
        leaves,
        logic_mode: effectiveMode,
        min_hit: effectiveMinHit,
        tier,
        boost_score: boostScore,
        llm_reason: ruleReason,
        approve: true,
      };
      if (susEditor.ruleId) {
        await updateGeneratedRule(susEditor.ruleId, payload);
      } else {
        await createGeneratedRule(payload);
      }
      message.success(susEditor.isCreate ? '规则已新增并通过审核' : '规则修改已保存并通过审核');
      setSusEditor(null);
      await onChanged();
    } catch (err) {
      message.error(errDetail(err) || '保存失败');
    } finally {
      setRuleSaving(false);
    }
  };

  const submitDifferentialRule = async () => {
    if (!diffEditor || ruleSaving) return;
    if (!targetDiseaseName.trim()) {
      message.warning('请填写待鉴别疾病名称');
      return;
    }
    if (diffLeaves.length < 1 || diffLeaves.length > 8) {
      message.warning('鉴别诊断规则需要 1 至 8 个条件项');
      return;
    }
    setRuleSaving(true);
    try {
      const payload = {
        disease_code: diffEditor.diseaseCode,
        disease_name: diffEditor.diseaseName,
        rule_category: diffEditor.ruleCategory,
        target_disease_code: targetDiseaseCode.trim() || undefined,
        target_disease_name: targetDiseaseName.trim(),
        priority: diffPriority,
        diff_summary: diffSummary.trim(),
        logic_mode: 'differential' as const,
        leaves: diffLeaves,
        approve: true,
      };
      if (diffEditor.ruleId) {
        await updateGeneratedRule(diffEditor.ruleId, payload);
      } else {
        await createGeneratedRule(payload);
      }
      message.success(diffEditor.isCreate ? '鉴别规则已新增并通过审核' : '鉴别规则已保存并通过审核');
      setDiffEditor(null);
      await onChanged();
    } catch (err) {
      message.error(errDetail(err) || '保存失败');
    } finally {
      setRuleSaving(false);
    }
  };

  const dialogs = (
    <>
      <StandardEditModal
        editingStd={editingStd}
        stdForm={stdForm}
        stdSaving={stdSaving}
        setEditingStd={() => { if (!stdSaving) setEditingStd(null); }}
        submitStandardEdit={submitStandard}
      />
      <RuleEditModal
        isCreate={Boolean(susEditor?.isCreate)}
        editingRuleDiseaseName={susEditor?.diseaseName}
        categoryDisplayName={susEditor?.categoryDisplayName}
        minLeaves={susEditor?.minLeaves ?? 2}
        logicMode={logicMode}
        setLogicMode={setLogicMode}
        groupMap={groupMap}
        setGroupMap={setGroupMap}
        tier={tier}
        setTier={setTier}
        boostScore={boostScore}
        setBoostScore={setBoostScore}
        candidatesLoading={candidatesLoading}
        candidates={candidates}
        unavailableLeaves={unavailableLeaves}
        pickedEdges={pickedEdges}
        setPickedEdges={setPickedEdges}
        customLeaves={customLeaves}
        setCustomLeaves={setCustomLeaves}
        ruleMinHit={ruleMinHit}
        setRuleMinHit={setRuleMinHit}
        ruleReason={ruleReason}
        setRuleReason={setRuleReason}
        ruleSaving={ruleSaving}
        open={Boolean(susEditor)}
        onCancel={() => { if (!ruleSaving) setSusEditor(null); }}
        onOk={() => void submitSuspectedRule()}
      />
      <DifferentialRuleEditModal
        open={Boolean(diffEditor)}
        isCreate={Boolean(diffEditor?.isCreate)}
        anchorDiseaseName={diffEditor?.diseaseName}
        targetDiseaseName={targetDiseaseName}
        setTargetDiseaseName={setTargetDiseaseName}
        targetDiseaseCode={targetDiseaseCode}
        setTargetDiseaseCode={setTargetDiseaseCode}
        priority={diffPriority}
        setPriority={setDiffPriority}
        diffSummary={diffSummary}
        setDiffSummary={setDiffSummary}
        leaves={diffLeaves}
        setLeaves={setDiffLeaves}
        candidatesLoading={diffCandidatesLoading}
        candidates={diffCandidates}
        saving={ruleSaving}
        onCancel={() => { if (!ruleSaving) setDiffEditor(null); }}
        onOk={() => void submitDifferentialRule()}
      />
    </>
  );

  return { openEditStandard, openEditRule, openCreateRule, dialogs };
}
