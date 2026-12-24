import { useState } from 'react';
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Col, Input, Modal, Row, Select, Space, Spin, Tag, Typography } from 'antd';
import type { DiseaseRuleCandidate, LeafRole, RuleLeafSaveInput } from '../../../api/knowledge';
import { KIND_META, LEAF_ROLE_META, plainJudgmentText } from './shared';

export function DifferentialRuleEditModal(props: {
  open: boolean;
  isCreate: boolean;
  anchorDiseaseName?: string;
  targetDiseaseName: string;
  setTargetDiseaseName: (v: string) => void;
  targetDiseaseCode: string;
  setTargetDiseaseCode: (v: string) => void;
  priority: 'MUST_RULE_OUT' | 'COMMON';
  setPriority: (v: 'MUST_RULE_OUT' | 'COMMON') => void;
  diffSummary: string;
  setDiffSummary: (v: string) => void;
  leaves: RuleLeafSaveInput[];
  setLeaves: (next: RuleLeafSaveInput[]) => void;
  candidatesLoading: boolean;
  candidates: DiseaseRuleCandidate[];
  saving: boolean;
  onCancel: () => void;
  onOk: () => void;
}) {
  const {
    open,
    isCreate,
    anchorDiseaseName,
    targetDiseaseName,
    setTargetDiseaseName,
    targetDiseaseCode,
    setTargetDiseaseCode,
    priority,
    setPriority,
    diffSummary,
    setDiffSummary,
    leaves,
    setLeaves,
    candidatesLoading,
    candidates,
    saving,
    onCancel,
    onOk,
  } = props;

  const [newRole, setNewRole] = useState<LeafRole>('SUPPORT_TARGET');
  const [newKind, setNewKind] = useState<'exam' | 'lab' | 'symptom'>('exam');
  const [newName, setNewName] = useState('');
  const [newDir, setNewDir] = useState<string>('POS');

  const addCustomLeaf = () => {
    const clean = newName.trim();
    if (!clean) return;
    setLeaves([
      ...leaves,
      {
        leaf_role: newRole,
        item_kind: newKind,
        item_name: clean,
        judgment: {
          kind: 'direction',
          direction: newRole === 'SUGGEST_TEST' ? 'POS' : newDir,
        },
      },
    ]);
    setNewName('');
  };

  const addCandidateLeaf = (cand: DiseaseRuleCandidate, role: LeafRole) => {
    const exists = leaves.some(
      (l) =>
        (l.leaf_role || 'SUPPORT_TARGET') === role &&
        ((cand.edge_id && l.edge_id === cand.edge_id) || l.item_name === cand.item_name),
    );
    if (exists) return;
    setLeaves([
      ...leaves,
      {
        edge_id: cand.edge_id || undefined,
        standard_id: cand.standard_id || undefined,
        leaf_role: role,
        item_kind: cand.item_kind,
        item_code: cand.item_code,
        item_name: cand.item_name,
        judgment: role === 'SUGGEST_TEST' ? { kind: 'direction', direction: 'POS' } : cand.judgment,
        evidence_text: cand.evidence_text,
        source_name: cand.source_name,
      },
    ]);
  };

  return (
    <Modal
      title={`${isCreate ? '新增' : '修改'}鉴别诊断规则${anchorDiseaseName ? ` — 主病：${anchorDiseaseName}` : ''}`}
      width={760}
      open={open}
      onCancel={onCancel}
      onOk={onOk}
      confirmLoading={saving}
      okButtonProps={{ disabled: !targetDiseaseName.trim() || leaves.length === 0 }}
      okText="保存并通过审核"
      cancelText="取消"
      destroyOnHidden
    >
      <Spin spinning={candidatesLoading}>
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <Row gutter={12}>
            <Col span={10}>
              <Typography.Text strong>待鉴别疾病 B 名称：</Typography.Text>
              <Input
                style={{ marginTop: 4 }}
                value={targetDiseaseName}
                onChange={(e) => setTargetDiseaseName(e.target.value)}
                placeholder="例如：急性心包炎 / 气胸 / 急性肺动脉栓塞"
              />
            </Col>
            <Col span={7}>
              <Typography.Text strong>目标病编码（选填）：</Typography.Text>
              <Input
                style={{ marginTop: 4 }}
                value={targetDiseaseCode}
                onChange={(e) => setTargetDiseaseCode(e.target.value)}
                placeholder="如 I30.900"
              />
            </Col>
            <Col span={7}>
              <Typography.Text strong>鉴别优先级：</Typography.Text>
              <Select
                style={{ marginTop: 4, width: '100%' }}
                value={priority}
                onChange={(v) => setPriority(v as 'MUST_RULE_OUT' | 'COMMON')}
                options={[
                  { value: 'COMMON', label: '常规鉴别' },
                  { value: 'MUST_RULE_OUT', label: '高危必排（重点提醒）' },
                ]}
              />
            </Col>
          </Row>

          {/* 已配置条件项按角色展示 */}
          <div>
            <Typography.Text strong>已配置鉴别条件（{leaves.length} / 8 项）：</Typography.Text>
            <div
              style={{
                marginTop: 6,
                border: '1px solid #e2e8f0',
                borderRadius: 8,
                padding: 8,
                maxHeight: 200,
                overflowY: 'auto',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                background: '#f8fafc',
              }}
            >
              {leaves.length === 0 ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  请从下方录入或从候选池添加支持 / 排除该病的检验依据、检查依据或症状
                </Typography.Text>
              ) : (
                leaves.map((lf, idx) => {
                  const role = (lf.leaf_role || 'SUPPORT_TARGET') as LeafRole;
                  const meta = LEAF_ROLE_META[role];
                  const km = KIND_META[lf.item_kind || 'exam'] || KIND_META.exam;
                  return (
                    <div
                      key={`${role}-${lf.item_name}-${idx}`}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        padding: '4px 8px',
                        borderRadius: 6,
                        background: '#fff',
                        border: `1px solid ${meta.border}`,
                      }}
                    >
                      <Space size={6} wrap style={{ minWidth: 0 }}>
                        <Select
                          size="small"
                          value={role}
                          onChange={(val) => {
                            const copy = [...leaves];
                            copy[idx] = { ...lf, leaf_role: val as LeafRole };
                            setLeaves(copy);
                          }}
                          style={{ width: 96 }}
                          options={[
                            { value: 'SUPPORT_TARGET', label: '支持该病' },
                            { value: 'RULE_OUT_TARGET', label: '排除该病' },
                          ]}
                        />
                        <Tag color={km.color} style={{ margin: 0 }}>{km.label}</Tag>
                        <Typography.Text strong>{lf.item_name}</Typography.Text>
                        {role !== 'SUGGEST_TEST' && (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            （{plainJudgmentText(lf.judgment, lf.item_kind)}）
                          </Typography.Text>
                        )}
                      </Space>
                      <Button
                        size="small"
                        type="text"
                        danger
                        icon={<DeleteOutlined />}
                        onClick={() => setLeaves(leaves.filter((_, i) => i !== idx))}
                      />
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {/* 快速录入一项 */}
          <div style={{ padding: '8px 10px', borderRadius: 6, background: '#fafafa', border: '1px dashed #cbd5e1' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 6 }}>
              手工添加支持 / 排除依据（仅限检验依据、检查依据、症状）：
            </Typography.Text>
            <Space wrap size={6}>
              <Select
                size="small"
                value={newRole}
                onChange={(v) => {
                  const r = v as LeafRole;
                  setNewRole(r);
                  if (r === 'RULE_OUT_TARGET') setNewDir('NEG');
                  else setNewDir('POS');
                }}
                style={{ width: 96 }}
                options={[
                  { value: 'SUPPORT_TARGET', label: '支持该病' },
                  { value: 'RULE_OUT_TARGET', label: '排除该病' },
                ]}
              />
              <Select
                size="small"
                value={newKind}
                onChange={(v) => {
                  const k = v as 'exam' | 'lab' | 'symptom';
                  setNewKind(k);
                  if (k === 'lab' && newRole === 'SUPPORT_TARGET') setNewDir('HIGH');
                  else if (newRole === 'RULE_OUT_TARGET') setNewDir('NEG');
                  else setNewDir('POS');
                }}
                style={{ width: 96 }}
                options={[
                  { value: 'exam', label: '检查依据' },
                  { value: 'lab', label: '检验依据' },
                  { value: 'symptom', label: '症状' },
                ]}
              />
              <Input
                size="small"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                onPressEnter={addCustomLeaf}
                placeholder="输入依据名（如 D-二聚体 / PR段压低 / 心包摩擦音）"
                style={{ width: 260 }}
              />
              {newRole !== 'SUGGEST_TEST' && (
                <Select
                  size="small"
                  value={newDir}
                  onChange={setNewDir}
                  style={{ width: 100 }}
                  options={
                    newKind === 'lab'
                      ? [
                          { value: 'HIGH', label: '偏高' },
                          { value: 'LOW', label: '偏低' },
                          { value: 'POS', label: '阳性' },
                          { value: 'NEG', label: '阴性/正常' },
                        ]
                      : [
                          { value: 'POS', label: '阳性/有' },
                          { value: 'NEG', label: '阴性/无' },
                        ]
                  }
                />
              )}
              <Button size="small" type="primary" icon={<PlusOutlined />} onClick={addCustomLeaf} disabled={leaves.length >= 8}>
                添加
              </Button>
            </Space>
          </div>

          {candidates.length > 0 && (
            <div>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                也可从主病「{anchorDiseaseName}」已有检验依据 / 检查依据 / 症状快速加入：
              </Typography.Text>
              <div style={{ marginTop: 4, maxHeight: 110, overflowY: 'auto', display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {candidates.slice(0, 12).map((cand, idx) => (
                  <Button
                    key={`${cand.edge_id || cand.item_code}-${idx}`}
                    size="small"
                    onClick={() => addCandidateLeaf(cand, 'SUPPORT_TARGET')}
                    disabled={leaves.length >= 8}
                  >
                    + {cand.item_name}{cand.population_scope ? '（' + cand.population_scope_label + '）' : ''}
                  </Button>
                ))}
              </div>
            </div>
          )}

          <div>
            <Typography.Text strong>临床鉴别要点说明（展示给医生参考）：</Typography.Text>
            <Input.TextArea
              rows={2}
              style={{ marginTop: 4 }}
              value={diffSummary}
              onChange={(e) => setDiffSummary(e.target.value)}
              placeholder="例如：发热、胸膜刺激性疼痛，前倾坐位时减轻，PR段压低，ST段呈弓背向下型抬高"
            />
          </div>
        </Space>
      </Spin>
    </Modal>
  );
}
