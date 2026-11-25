import { Form, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import {
  listDiseaseRuleCandidates,
  updateGeneratedRule,
  updateStandardJudgment,
  type BasisStandard,
  type DiseaseRuleCandidate,
  type GeneratedRule,
  type StandardJudgment,
} from '../../../api/knowledge';
import { RuleEditModal } from './RuleEditModal';
import { StandardEditModal } from './StandardEditModal';
import { errDetail, type JudgmentFormValues } from './shared';

export function useRuleReviewEditors(onChanged: () => void | Promise<void>) {
  const [editingStd, setEditingStd] = useState<BasisStandard | null>(null);
  const [stdForm] = Form.useForm<JudgmentFormValues>();
  const [stdSaving, setStdSaving] = useState(false);
  const [editingRule, setEditingRule] = useState<GeneratedRule | null>(null);
  const [candidates, setCandidates] = useState<DiseaseRuleCandidate[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [pickedEdges, setPickedEdges] = useState<string[]>([]);
  const [ruleMinHit, setRuleMinHit] = useState(2);
  const [ruleReason, setRuleReason] = useState('');
  const [ruleSaving, setRuleSaving] = useState(false);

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
    setCandidates([]);
    setCandidatesLoading(true);
    setPickedEdges((rule.condition.leaves || []).map((leaf) => leaf.edge_id || leaf.lab_code).filter(Boolean));
    setRuleMinHit(rule.min_hit || 2);
    setRuleReason(rule.llm_reason || '');
    setEditingRule(rule);
  }, []);

  useEffect(() => {
    if (!editingRule) return;
    let cancelled = false;
    listDiseaseRuleCandidates(editingRule.disease_code)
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
  }, [editingRule]);

  const candidateIds = new Set(candidates.map((candidate) => candidate.edge_id));
  const unavailableLeaves = candidatesLoading ? [] : (editingRule?.condition.leaves || []).flatMap((leaf) => {
    const id = leaf.edge_id || leaf.lab_code;
    return id && pickedEdges.includes(id) && !candidateIds.has(id) ? [{ id, name: leaf.lab_name || leaf.lab_code }] : [];
  });

  const submitRule = async () => {
    if (!editingRule || candidatesLoading || unavailableLeaves.length || !candidates.length || ruleSaving) return;
    if (pickedEdges.length < 2 || pickedEdges.length > 6) {
      message.warning('组合规则需要勾选 2 至 6 个指标');
      return;
    }
    const existingGroups = new Map((editingRule.condition.leaves || []).map((leaf, index) =>
      [leaf.edge_id || leaf.lab_code, leaf.group_no ?? index + 1],
    ));
    const usedGroups = new Set(pickedEdges.map((edgeId) => existingGroups.get(edgeId)));
    const availableGroups = [1, 2, 3, 4, 5, 6].filter((group) => !usedGroups.has(group));
    const leaves = pickedEdges.map((edge_id) => ({
      edge_id,
      group_no: existingGroups.get(edge_id) ?? availableGroups.shift(),
    }));
    if (editingRule.condition.logic_mode === 'all_groups' && new Set(leaves.map((leaf) => leaf.group_no)).size < 2) {
      message.warning('各组均须满足的规则至少需要保留两组条件');
      return;
    }
    setRuleSaving(true);
    try {
      await updateGeneratedRule(editingRule.id, {
        disease_code: editingRule.disease_code,
        disease_name: editingRule.disease_name,
        leaves,
        logic_mode: editingRule.condition.logic_mode || 'k_of_n',
        min_hit: Math.min(ruleMinHit, pickedEdges.length),
        tier: editingRule.condition.tier,
        boost_score: editingRule.condition.boost_score,
        llm_reason: ruleReason,
        approve: true,
      });
      message.success('规则修改已保存并通过审核');
      setEditingRule(null);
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
        editingRuleDiseaseName={editingRule?.disease_name}
        logicMode={editingRule?.condition.logic_mode}
        candidatesLoading={candidatesLoading}
        candidates={candidates}
        unavailableLeaves={unavailableLeaves}
        pickedEdges={pickedEdges}
        setPickedEdges={setPickedEdges}
        ruleMinHit={ruleMinHit}
        setRuleMinHit={setRuleMinHit}
        ruleReason={ruleReason}
        setRuleReason={setRuleReason}
        ruleSaving={ruleSaving}
        open={Boolean(editingRule)}
        onCancel={() => { if (!ruleSaving) setEditingRule(null); }}
        onOk={() => void submitRule()}
      />
    </>
  );

  return { openEditStandard, openEditRule, dialogs };
}
