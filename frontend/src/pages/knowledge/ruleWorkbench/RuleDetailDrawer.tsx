import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { CheckOutlined, EditOutlined } from '@ant-design/icons';
import { Button, Col, Divider, Drawer, InputNumber, Row, Segmented, Slider, Space, Switch, Tag, Typography } from 'antd';
import { GeneratedRule, GeneratedRuleLeaf } from '../../../api/knowledge';
import {
  RuleEvalSummary,
  SimLeafInput,
  buildPresetInputs,
  evaluateRule,
  isQuantitativeJudgment,
  leafKey,
  parseReferenceRange,
} from '../../../utils/ruleEvaluator';
// 复查实报：本地试算与后端 judgment.py 在"缺参考区间"等边界仍有分叉，
// 页面改为以后端 simulate 结果为准（防抖异步），本地仅作即时预览兜底。
import { simulateGeneratedRule } from '../../../api/knowledge';
import { EcgReview } from './EcgReview';
import { DIFF_STATUS_META, KIND_META, LEAF_ROLE_META, STATUS_META, WireItem, plainJudgmentText, isRuleApprovable } from './shared';

export function RuleDetailDrawer(props: {
  detailRule: GeneratedRule | null;
  onClose: () => void;
  handleApproveRule: (rule: GeneratedRule) => void;
  handleRejectRule: (rule: GeneratedRule) => void;
  openEditRule: (rule: GeneratedRule) => void;
  openEditStandardById: (standardId?: string | null) => void;
}) {
  const { detailRule, onClose, handleApproveRule, handleRejectRule, openEditRule, openEditStandardById } = props;
  const [simInputs, setSimInputs] = useState<Record<string, SimLeafInput>>({});
  const ecgReview = !!detailRule?.quality_flags?.includes('rule_structured_ecg_review');

  const [scopeConfirmed, setScopeConfirmed] = useState(false);
  const populationScope = scopeConfirmed ? detailRule?.population_scope || '' : '';

  // 详情抽屉内图形连线测量 Refs
  const stageRef = useRef<HTMLDivElement | null>(null);
  const leafRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const gateRef = useRef<HTMLDivElement | null>(null);
  const targetRef = useRef<HTMLDivElement | null>(null);
  const [wires, setWires] = useState<WireItem[]>([]);

  useEffect(() => {
    setScopeConfirmed(false);
    if (!detailRule) {
      setSimInputs({});
      return;
    }
    setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'positive'));
  }, [detailRule?.id, detailRule?.updated_at]);

  // 后端权威试算结果（到达后覆盖本地即时预览）
  const [remoteEval, setRemoteEval] = useState<RuleEvalSummary | null>(null);
  // 复查实报：快速切换规则/连续拖滑杆时，旧请求可能晚到覆盖新结果——
  // 序号护栏：只有最新一次发起的响应才允许落地。
  const simSeqRef = useRef(0);

  useEffect(() => {
    setRemoteEval(null);
    if (!detailRule || ecgReview) return;
    const leaves = detailRule.condition.leaves || [];
    const seq = ++simSeqRef.current;
    const timer = setTimeout(() => {
      const findings = leaves.map((leaf, i) => {
        const inp = simInputs[leafKey(leaf, i)];
        const parsed = parseReferenceRange(leaf.reference_range);
        // 化验项偏高 / 偏低只发真实的参考上限：没有区间时由后端按化验单自带的方向标记判定，不发假上限
        const isLabDirection = leaf.judgment?.kind === 'direction' && leaf.item_kind === 'lab';
        return {
          leaf_index: i,
          leaf_role: leaf.leaf_role,
          code: leaf.lab_code,
          name: leaf.lab_name,
          available: inp ? inp.available : false,
          dir: inp?.dir || 'POS',
          value: Number(inp?.value ?? 0),
          ref_upper: isLabDirection ? Number(parsed?.upper ?? 0) : Number(inp?.refUpper ?? parsed?.upper ?? 0),
          ref_lower: Number(parsed?.lower ?? 0),
          unit: inp?.unit || '',
        };
      });
      simulateGeneratedRule(detailRule.id, findings, populationScope)
        .then((r) => {
          if (seq !== simSeqRef.current) return; // 旧响应晚到：丢弃
          const groupCount = new Set(leaves.map((l, i) => l.group_no ?? i + 1)).size;
          setRemoteEval({
            triggered: r.triggered,
            diffStatus: r.diff_status,
            supports: r.supports,
            againsts: r.againsts,
            missingTests: r.missing_tests,
            leafResults: (r.leaf_results || []).map((x) => ({ matched: x.matched, detail: x.detail })),
            hitLeaves: r.hit_leaves ?? 0,
            unknownLeaves: (r.leaf_results || []).filter((x) => x.matched === null).length,
            groupHits: r.group_hits ?? 0,
            totalGroups: groupCount,
            explanation: r.explanation || '',
          });
        })
        .catch(() => { /* 后端不可用：保持本地预览 */ });
    }, 400);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailRule?.id, detailRule?.updated_at, simInputs, populationScope, ecgReview]);

  const simEval = useMemo<RuleEvalSummary | null>(() => {
    if (!detailRule || ecgReview) return null;
    return remoteEval ?? evaluateRule(detailRule, simInputs, populationScope);
  }, [detailRule, simInputs, remoteEval, populationScope, ecgReview]);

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

  return (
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
      onClose={onClose}
      extra={
        detailRule && (
          <Space>
            {(detailRule.status === 'pending' || detailRule.status === 'stale') && (
              <Button type="primary" disabled={!isRuleApprovable(detailRule)} icon={<CheckOutlined />} onClick={() => void handleApproveRule(detailRule)}>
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
      {detailRule && ecgReview && <EcgReview rule={detailRule} key={detailRule.id + detailRule.updated_at} />}
      {detailRule && simEval && (
        <Space orientation="vertical" size={20} style={{ width: '100%' }}>
          {!isRuleApprovable(detailRule) && (
            <Typography.Text type="warning">{detailRule.flag_labels?.join('；') || '请先核对规则条件及来源'}</Typography.Text>
          )}
          {detailRule.llm_reason && <Typography.Text type="secondary">{detailRule.llm_reason}</Typography.Text>}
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
                    const isDiff = detailRule.rule_category === 'differential' || detailRule.condition.logic_mode === 'differential';
                    const roleMeta = LEAF_ROLE_META[leaf.leaf_role || 'SUPPORT_TARGET'];
                    const isAllGroups = detailRule.condition.logic_mode === 'all_groups';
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
                          <Space size={6} wrap>
                            {isDiff && roleMeta && (
                              <Tag style={{ margin: 0, background: roleMeta.bg, borderColor: roleMeta.border, color: roleMeta.color }}>
                                {roleMeta.label}
                              </Tag>
                            )}
                            {isAllGroups && (
                              <Tag color="default" style={{ margin: 0, fontSize: 11 }}>
                                第 {leaf.group_no ?? idx + 1} 组
                              </Tag>
                            )}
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
                          {leaf.leaf_role === 'SUGGEST_TEST' ? '需确认是否已完成该检查' : plainJudgmentText(leaf.judgment, leaf.item_kind)}
                        </div>
                        {simEval.leafResults[idx]?.detail && (
                          <div style={{ marginTop: 2, fontSize: 12, color: '#475569' }}>
                            {simEval.leafResults[idx].detail}
                          </div>
                        )}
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
                    <div style={{ fontSize: 12, color: '#64748b' }}>
                      {detailRule.rule_category === 'differential' || detailRule.condition.logic_mode === 'differential' ? '鉴别评估' : '组合条件'}
                    </div>
                    <div style={{ fontWeight: 700, fontSize: 13, color: '#0f172a', marginTop: 2 }}>
                      {detailRule.rule_category === 'differential' || detailRule.condition.logic_mode === 'differential'
                        ? '支持 / 排除 / 补查'
                        : detailRule.condition.logic_mode === 'all_groups'
                        ? `全部 ${simEval.totalGroups} 组均满足（组内任一）`
                        : detailRule.min_hit >= (detailRule.condition.leaves || []).length
                        ? '全部同时满足'
                        : `${(detailRule.condition.leaves || []).length} 项满足 ${detailRule.min_hit} 项`}
                    </div>
                    {detailRule.rule_category !== 'differential' && (
                      <div style={{ marginTop: 4, color: '#475569', fontSize: 12 }}>
                        {detailRule.condition.logic_mode === 'all_groups'
                          ? `当前命中 ${simEval.groupHits}/${simEval.totalGroups} 组`
                          : `当前命中 ${simEval.hitLeaves}/${detailRule.condition.leaves.length} 项`}
                      </div>
                    )}
                  </div>
                </div>

                {/* 右：CDSS 推荐结果 */}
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
                    <div style={{ fontSize: 12, color: '#64748b' }}>CDSS 推荐预览</div>
                    {detailRule.rule_category === 'differential' || detailRule.condition.logic_mode === 'differential' ? (
                      <>
                        <div style={{ fontSize: 12, color: '#475569', marginTop: 2 }}>
                          锚疾病：{detailRule.disease_name}
                        </div>
                        <div style={{ fontSize: 15, fontWeight: 700, color: '#0f172a', marginTop: 4 }}>
                          鉴别：{detailRule.target_disease_name || detailRule.condition.target_disease_name}
                        </div>
                        <div style={{ marginTop: 6 }}>
                          <Tag color={(simEval.diffStatus && DIFF_STATUS_META[simEval.diffStatus]?.color) || 'default'}>
                            {(simEval.diffStatus && DIFF_STATUS_META[simEval.diffStatus]?.label) || '待评估'}
                          </Tag>
                        </div>
                      </>
                    ) : (
                      <>
                        <div style={{ fontSize: 15, fontWeight: 700, color: '#0f172a', marginTop: 4 }}>
                          疑似：{detailRule.disease_name}
                        </div>
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>{detailRule.disease_code}</Typography.Text>
                        {isRuleApprovable(detailRule) && detailRule.condition.boost_score != null && (
                          <div style={{ marginTop: 6 }}>
                            <Tag color="blue">
                              {detailRule.condition.tier === 'early' ? '早期疑似' : '强信号'} +{detailRule.condition.boost_score}
                            </Tag>
                          </div>
                        )}
                        <div style={{ marginTop: 6 }}>
                          <Tag color={simEval.triggered ? 'success' : 'default'}>
                            {simEval.triggered ? '✓ 当前模拟已触发' : '当前模拟未触发'}
                          </Tag>
                        </div>
                      </>
                    )}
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
                  onClick={() => setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'missing_lab'))}
                >
                  填入缺项示例
                </Button>
                <Button
                  size="small"
                  onClick={() => setSimInputs(buildPresetInputs(detailRule.condition.leaves || [], 'negative'))}
                >
                  填入未达标示例
                </Button>
              </Space>
            </div>

            {detailRule.population_scope && (
              <Space style={{ marginBottom: 12 }}>
                模拟患者符合适用人群（{detailRule.population_scope_label || detailRule.population_scope}）
                <Switch
                  checked={scopeConfirmed}
                  onChange={(value) => { setRemoteEval(null); setScopeConfirmed(value); }}
                  checkedChildren="符合"
                  unCheckedChildren="未确认"
                />
              </Space>
            )}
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
                const sliderMax = Number(Math.max(0.1, baseMax, inp.value).toPrecision(3));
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
                          checkedChildren={leaf.item_kind === 'symptom' ? '已问' : '已查'}
                          unCheckedChildren={leaf.item_kind === 'symptom' ? '未问' : '未查'}
                          onChange={(c) => setSimInputs((p) => ({ ...p, [k]: { ...inp, available: c } }))}
                        />
                      </div>
                      {inp.available ? (
                        leaf.leaf_role === 'SUGGEST_TEST' ? (
                          <Typography.Text type="success" style={{ fontSize: 12 }}>
                            患者已完成该检查，医生端将自动移除此补查建议
                          </Typography.Text>
                        ) : isQuant ? (
                          <>
                            {(leaf.judgment?.kind === 'percentile' || leaf.judgment?.kind === 'uln_multiplier') && (
                              <Space size={6}>
                                <Typography.Text type="secondary">模拟参考上限</Typography.Text>
                                <InputNumber
                                  size="small"
                                  min={0}
                                  value={inp.refUpper}
                                  onChange={(v) => setSimInputs((p) => ({ ...p, [k]: { ...inp, refUpper: v ?? 0, refText: '' } }))}
                                />
                                {inp.unit}
                              </Space>
                            )}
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
                              leaf.item_kind === 'symptom'
                                ? [
                                    { value: 'POS', label: '有此症状' },
                                    { value: 'NEG', label: '无此症状' },
                                  ]
                                : leaf.judgment?.direction === 'HIGH' || leaf.judgment?.direction === 'LOW'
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
                          {leaf.item_kind === 'symptom' ? '模拟患者尚未询问该症状' : '模拟患者尚未做该项检查'}
                        </Typography.Text>
                      )}
                    </div>
                  </Col>
                );
              })}
            </Row>
            <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 6, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
              <Typography.Text style={{ fontSize: 13 }}>{simEval.explanation}</Typography.Text>
              {(simEval.supports?.length || simEval.againsts?.length || simEval.missingTests?.length) ? (
                <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                  {simEval.supports && simEval.supports.length > 0 && (
                    <div><strong style={{ color: '#15803d' }}>命中支持依据：</strong>{simEval.supports.join('；')}</div>
                  )}
                  {simEval.againsts && simEval.againsts.length > 0 && (
                    <div><strong style={{ color: '#0369a1' }}>命中不支持/排除：</strong>{simEval.againsts.join('；')}</div>
                  )}
                  {simEval.missingTests && simEval.missingTests.length > 0 && (
                    <div><strong style={{ color: '#c2410c' }}>建议补查：</strong>{simEval.missingTests.join('、')}</div>
                  )}
                </div>
              ) : null}
            </div>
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
  );
}
