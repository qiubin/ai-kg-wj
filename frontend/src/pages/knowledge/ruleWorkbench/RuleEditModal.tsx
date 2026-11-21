import { type Dispatch, type SetStateAction } from 'react';
import { Checkbox, Col, Input, InputNumber, Modal, Row, Space, Spin, Tag, Typography } from 'antd';
import type { DiseaseRuleCandidate } from '../../../api/knowledge';
import { KIND_META, plainJudgmentText } from './shared';

export function RuleEditModal(props: {
  editingRuleDiseaseName: string | undefined;
  candidatesLoading: boolean;
  candidates: DiseaseRuleCandidate[];
  pickedEdges: string[];
  setPickedEdges: Dispatch<SetStateAction<string[]>>;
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
    editingRuleDiseaseName,
    candidatesLoading,
    candidates,
    pickedEdges,
    setPickedEdges,
    ruleMinHit,
    setRuleMinHit,
    ruleReason,
    setRuleReason,
    ruleSaving,
    open,
    onCancel,
    onOk,
  } = props;
  return (
    <Modal
      title={editingRuleDiseaseName ? `修改组合规则 — ${editingRuleDiseaseName}` : ''}
      width={580}
      open={open}
      onCancel={onCancel}
      onOk={onOk}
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
  );
}
