import { useState, type Dispatch, type SetStateAction } from 'react';
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { Alert, Button, Checkbox, Col, Input, InputNumber, Modal, Row, Segmented, Select, Space, Spin, Tag, Typography } from 'antd';
import type { DiseaseRuleCandidate, RuleLeafSaveInput } from '../../../api/knowledge';
import { candidateKey, KIND_META, plainJudgmentText } from './shared';

export function RuleEditModal(props: {
  isCreate: boolean;
  editingRuleDiseaseName: string | undefined;
  categoryDisplayName?: string;
  minLeaves?: number;
  logicMode: 'k_of_n' | 'all_groups';
  setLogicMode: (v: 'k_of_n' | 'all_groups') => void;
  groupMap: Record<string, number>;
  setGroupMap: Dispatch<SetStateAction<Record<string, number>>>;
  tier: 'confirm' | 'early';
  setTier: (v: 'confirm' | 'early') => void;
  boostScore: number;
  setBoostScore: (v: number) => void;
  candidatesLoading: boolean;
  candidates: DiseaseRuleCandidate[];
  unavailableLeaves: { id: string; name: string }[];
  pickedEdges: string[];
  setPickedEdges: Dispatch<SetStateAction<string[]>>;
  customLeaves: RuleLeafSaveInput[];
  setCustomLeaves: Dispatch<SetStateAction<RuleLeafSaveInput[]>>;
  ruleMinHit: number;
  setRuleMinHit: (v: number) => void;
  ruleReason: string;
  setRuleReason: (v: string) => void;
  ruleSaving: boolean;
  open: boolean;
  onCancel: () => void;
  onOk: () => void;
}) {
  const {
    isCreate,
    editingRuleDiseaseName,
    categoryDisplayName,
    minLeaves = 2,
    logicMode,
    setLogicMode,
    groupMap,
    setGroupMap,
    tier,
    setTier,
    boostScore,
    setBoostScore,
    candidatesLoading,
    candidates,
    unavailableLeaves,
    pickedEdges,
    setPickedEdges,
    customLeaves,
    setCustomLeaves,
    ruleMinHit,
    setRuleMinHit,
    ruleReason,
    setRuleReason,
    ruleSaving,
    open,
    onCancel,
    onOk,
  } = props;

  const [newKind, setNewKind] = useState<'lab' | 'exam' | 'symptom'>('lab');
  const [newName, setNewName] = useState('');
  const [newDir, setNewDir] = useState('HIGH');

  const minRequired = Math.max(1, Number(minLeaves || 1));
  const totalCount = pickedEdges.length + customLeaves.length;
  const catLabel = categoryDisplayName || '疑似疾病规则';

  const handleAddCustom = () => {
    const clean = newName.trim();
    if (!clean || totalCount >= 6) return;
    const exists = customLeaves.some((l) => l.item_kind === newKind && (l.item_name || '').trim() === clean);
    if (exists) return;
    setCustomLeaves((prev) => [
      ...prev,
      {
        item_kind: newKind,
        item_name: clean,
        group_no: Math.min(4, pickedEdges.length + prev.length + 1),
        judgment: { kind: 'direction', direction: newDir },
      },
    ]);
    setNewName('');
  };

  return (
    <Modal
      title={editingRuleDiseaseName ? `${isCreate ? '新增' : '修改'}${catLabel} — ${editingRuleDiseaseName}` : ''}
      width={720}
      open={open}
      onCancel={onCancel}
      onOk={onOk}
      confirmLoading={ruleSaving}
      okButtonProps={{
        disabled: candidatesLoading || unavailableLeaves.length > 0 || totalCount < minRequired || totalCount > 6,
      }}
      okText="保存并通过审核"
      cancelText="取消"
      destroyOnHidden
    >
      <Spin spinning={candidatesLoading}>
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          {unavailableLeaves.length > 0 && (
            <Alert
              type="warning"
              showIcon
              title="部分原有条件已不可用"
              description={(
                <Space direction="vertical" size={4}>
                  <Typography.Text>取消勾选下列条件，并从可用指标或手工区补充替代项。</Typography.Text>
                  {unavailableLeaves.map(({ id, name }) => (
                    <Checkbox key={id} checked onChange={() => setPickedEdges((ids) => ids.filter((value) => value !== id))}>
                      {name}
                    </Checkbox>
                  ))}
                </Space>
              )}
            />
          )}

          <Row gutter={16} align="middle">
            <Col span={12}>
              <Typography.Text strong style={{ marginRight: 8 }}>组合模式：</Typography.Text>
              <Segmented
                size="small"
                value={logicMode}
                onChange={(v) => setLogicMode(v as 'k_of_n' | 'all_groups')}
                options={[
                  { value: 'k_of_n', label: minRequired === 1 && totalCount === 1 ? '单条件/N选K' : 'N 选 K' },
                  { value: 'all_groups', label: '分组与或' },
                ]}
              />
            </Col>
            <Col span={12}>
              <Space size={8}>
                <Typography.Text strong>分级：</Typography.Text>
                <Select
                  size="small"
                  value={tier}
                  onChange={(v) => {
                    const nextTier = v as 'confirm' | 'early';
                    setTier(nextTier);
                    setBoostScore(nextTier === 'early' ? 25 : 35);
                  }}
                  style={{ width: 120 }}
                  options={[
                    { value: 'confirm', label: '确诊强信号' },
                    { value: 'early', label: '早期疑似' },
                  ]}
                />
                <InputNumber
                  size="small"
                  min={5}
                  max={100}
                  value={boostScore}
                  onChange={(v) => setBoostScore(Number(v || 25))}
                  addonBefore="+"
                  style={{ width: 92 }}
                />
              </Space>
            </Col>
          </Row>

          <div>
            <Typography.Text strong>
              从图谱依据池勾选条件（至少 {minRequired} 项，最多 6 项，当前已选 {totalCount} 项）：
            </Typography.Text>
            <div
              style={{
                marginTop: 8,
                maxHeight: 210,
                overflowY: 'auto',
                border: '1px solid #e5e7eb',
                borderRadius: 8,
                padding: '6px 10px',
              }}
            >
              {candidates.length === 0 ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  当前病种暂无已抽取的图谱依据边，可直接在下方「手工添加条件」录入。
                </Typography.Text>
              ) : (
                candidates.map((cand, idx) => {
                  const key = candidateKey(cand);
                  const checked = pickedEdges.includes(key);
                  const km = KIND_META[cand.item_kind] || KIND_META.lab;
                  const gno = groupMap[key] ?? Math.min(4, idx + 1);
                  return (
                    <div
                      key={key}
                      style={{
                        padding: '6px 0',
                        borderBottom: '1px solid #f5f5f5',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                      }}
                    >
                      <Checkbox
                        checked={checked}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setPickedEdges((prev) => [...prev, key]);
                            setGroupMap((prev) => ({
                              ...prev,
                              [key]: prev[key] ?? Math.min(4, pickedEdges.length + customLeaves.length + 1),
                            }));
                          } else {
                            setPickedEdges((prev) => prev.filter((id) => id !== key));
                          }
                        }}
                      >
                        <Space size={6} wrap>
                          <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
                          {cand.population_scope && <Tag color="purple">{cand.population_scope_label || cand.population_scope}</Tag>}
                          <Typography.Text strong>{cand.item_name}</Typography.Text>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            （{plainJudgmentText(cand.judgment, cand.item_kind)}）
                          </Typography.Text>
                        </Space>
                      </Checkbox>
                      {logicMode === 'all_groups' && checked && (
                        <Select
                          size="small"
                          value={gno}
                          onChange={(v) => setGroupMap((prev) => ({ ...prev, [key]: Number(v) }))}
                          style={{ width: 92, flexShrink: 0 }}
                          options={[
                            { value: 1, label: '第 1 组' },
                            { value: 2, label: '第 2 组' },
                            { value: 3, label: '第 3 组' },
                            { value: 4, label: '第 4 组' },
                          ]}
                        />
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {/* 手工添加条件区：支持自定义规则或图谱依据不足时补充 */}
          <div style={{ padding: '8px 10px', borderRadius: 8, background: '#f8fafc', border: '1px dashed #cbd5e1' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 6 }}>
              手工添加条件（当图谱未抽取到该依据或配置自定义分类规则时使用）：
            </Typography.Text>
            <Space wrap size={6}>
              <Select
                size="small"
                value={newKind}
                onChange={(v) => {
                  const k = v as 'lab' | 'exam' | 'symptom';
                  setNewKind(k);
                  setNewDir(k === 'lab' ? 'HIGH' : 'POS');
                }}
                style={{ width: 84 }}
                options={[
                  { value: 'lab', label: '检验' },
                  { value: 'exam', label: '检查' },
                  { value: 'symptom', label: '症状' },
                ]}
              />
              <Input
                size="small"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                onPressEnter={handleAddCustom}
                placeholder="输入指标/检查/症状名称（如 休克 / D-二聚体）"
                style={{ width: 260 }}
              />
              <Select
                size="small"
                value={newDir}
                onChange={setNewDir}
                style={{ width: 108 }}
                options={
                  newKind === 'lab'
                    ? [
                        { value: 'HIGH', label: '高于上限 ↑' },
                        { value: 'LOW', label: '低于下限 ↓' },
                        { value: 'POS', label: '阳性 (+)' },
                        { value: 'NEG', label: '阴性 (-)' },
                      ]
                    : newKind === 'symptom'
                    ? [
                        { value: 'POS', label: '有此症状' },
                        { value: 'NEG', label: '无此症状' },
                      ]
                    : [
                        { value: 'POS', label: '检查阳性' },
                        { value: 'NEG', label: '检查阴性' },
                      ]
                }
              />
              <Button size="small" type="primary" icon={<PlusOutlined />} onClick={handleAddCustom} disabled={totalCount >= 6 || !newName.trim()}>
                添加条件
              </Button>
            </Space>

            {customLeaves.length > 0 && (
              <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                {customLeaves.map((lf, idx) => {
                  const k = lf.item_kind || 'lab';
                  const km = KIND_META[k] || KIND_META.lab;
                  return (
                    <div
                      key={`${k}-${lf.item_name}-${idx}`}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        padding: '4px 8px',
                        borderRadius: 6,
                        background: '#fff',
                        border: '1px solid #e2e8f0',
                      }}
                    >
                      <Space size={6} wrap>
                        <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
                        <Tag color="cyan" style={{ margin: 0 }}>手工</Tag>
                        <Typography.Text strong>{lf.item_name}</Typography.Text>
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          （{plainJudgmentText(lf.judgment, k)}）
                        </Typography.Text>
                      </Space>
                      <Space size={6}>
                        {logicMode === 'all_groups' && (
                          <Select
                            size="small"
                            value={lf.group_no || 1}
                            onChange={(v) => {
                              setCustomLeaves((prev) =>
                                prev.map((item, i) => (i === idx ? { ...item, group_no: Number(v) } : item)),
                              );
                            }}
                            style={{ width: 92 }}
                            options={[
                              { value: 1, label: '第 1 组' },
                              { value: 2, label: '第 2 组' },
                              { value: 3, label: '第 3 组' },
                              { value: 4, label: '第 4 组' },
                            ]}
                          />
                        )}
                        <Button
                          size="small"
                          type="text"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={() => setCustomLeaves((prev) => prev.filter((_, i) => i !== idx))}
                        />
                      </Space>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {logicMode === 'all_groups' ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              组间全部满足（AND），同组内条件任满足 1 项即算该组命中（OR）。至少保留 2 组不同组号。
            </Typography.Text>
          ) : totalCount > 1 ? (
            <Row gutter={16} align="middle">
              <Col span={13}>
                <Typography.Text strong>已选 {totalCount} 项中，至少满足几项算触发？</Typography.Text>
              </Col>
              <Col span={11}>
                <InputNumber
                  min={minRequired}
                  max={Math.max(minRequired, totalCount)}
                  value={Math.min(Math.max(minRequired, ruleMinHit), Math.max(minRequired, totalCount))}
                  onChange={(v) => setRuleMinHit(Number(v || minRequired))}
                  addonAfter="项"
                  style={{ width: '100%' }}
                />
              </Col>
            </Row>
          ) : null}

          <div>
            <Typography.Text strong>规则说明（选填）：</Typography.Text>
            <Input
              style={{ marginTop: 6 }}
              value={ruleReason}
              onChange={(e) => setRuleReason(e.target.value)}
              placeholder="一句话说明为什么该条件组合适用于当前规则分类"
            />
          </div>
        </Space>
      </Spin>
    </Modal>
  );
}
