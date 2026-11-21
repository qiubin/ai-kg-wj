import { Alert, Col, Form, Input, InputNumber, Modal, Row, Select } from 'antd';
import type { FormInstance } from 'antd';
import { BasisStandard } from '../../../api/knowledge';
import { JudgmentFormValues } from './shared';

export function StandardEditModal(props: {
  editingStd: BasisStandard | null;
  stdForm: FormInstance<JudgmentFormValues>;
  stdSaving: boolean;
  setEditingStd: (s: BasisStandard | null) => void;
  submitStandardEdit: () => void;
}) {
  const { editingStd, stdForm, stdSaving, setEditingStd, submitStandardEdit } = props;
  const kindWatch = Form.useWatch('kind', stdForm);
  return (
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
  );
}
