import { useState } from 'react';
import { Alert, Checkbox, InputNumber, Select, Space, Typography } from 'antd';
import type { GeneratedRule } from '../../../api/knowledge';

interface EcgCriteria {
  kind: 'structured_ecg';
  minimum_adjacent_leads: number;
  same_exam: boolean;
  new_onset: boolean;
  operator: string;
  unit: string;
  other_limb_or_chest_except_v2_v3: number;
  v2_v3: { male_age_cutoff: number; male_below: number; male_at_or_above: number; female: number };
}

// Only compare the values in the source. This review tool cannot return a CDSS decision.
export function reviewThresholds(value: unknown) {
  const c = value as Partial<EcgCriteria> | undefined;
  const v = c?.v2_v3;
  if (!v || c?.kind !== 'structured_ecg' || c.minimum_adjacent_leads !== 2 ||
      c.same_exam !== true || c.new_onset !== true || c.unit !== 'mm' || c.operator !== '>=' ||
      ![c.other_limb_or_chest_except_v2_v3, v.male_below, v.male_at_or_above, v.female, v.male_age_cutoff]
        .every(n => typeof n === 'number' && Number.isFinite(n) && n > 0)) return [];
  return [
    { label: '非 V2～V3 的相邻胸导联或肢体导联', value: c.other_limb_or_chest_except_v2_v3! },
    { label: `V2～V3 · 男性 < ${v.male_age_cutoff} 岁`, value: v.male_below },
    { label: `V2～V3 · 男性 ≥ ${v.male_age_cutoff} 岁`, value: v.male_at_or_above },
    { label: 'V2～V3 · 女性', value: v.female },
  ];
}

export function EcgReview({ rule }: { rule: GeneratedRule }) {
  const rows = rule.condition.leaves.flatMap(leaf => reviewThresholds(leaf.judgment));
  const [group, setGroup] = useState<number>();
  const [first, setFirst] = useState<number | null>(null);
  const [second, setSecond] = useState<number | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const selected = group === undefined ? undefined : rows[group];
  return <Space orientation="vertical" size={16} style={{ width: '100%' }}>
    <Alert type="warning" showIcon title="指南条件核对 · 仅供审核，不计分、不触发推荐" />
    {rule.evidence_texts.map((text, i) => <Typography.Text key={i}>{text}</Typography.Text>)}
    {rows.length === 4 && <>
      <Typography.Text strong>按原文选择同一组的两条相邻导联，跨组情况需单独复核</Typography.Text>
      <Select style={{ width: '100%' }} placeholder="选择导联及适用人群" value={group}
        options={rows.map((row, i) => ({ label: `${row.label} · ≥ ${row.value} mm`, value: i }))}
        onChange={i => { setGroup(i); setConfirmed(false); setFirst(null); setSecond(null); }} />
      <Checkbox checked={confirmed} onChange={e => setConfirmed(e.target.checked)}>
        已核对持续性缺血症状、同次检查及相邻导联新发改变
      </Checkbox>
      <Space wrap>
        <label>导联一 <InputNumber value={first} onChange={setFirst} /> mm</label>
        <label>导联二 <InputNumber value={second} onChange={setSecond} /> mm</label>
      </Space>
      <Typography.Text>{selected && confirmed && first !== null && second !== null
        ? `两条导联中有 ${[first, second].filter(v => v >= selected.value).length} 条达到所选原文阈值`
        : '请先核实前提并补齐两条导联的测量值。'}</Typography.Text>
    </>}
  </Space>;
}
