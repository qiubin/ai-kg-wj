import { Col, Form, Input, InputNumber, Modal, Row, Select } from 'antd';
import type { FormInstance } from 'antd';

interface BasicInfoModalProps {
  basicMode: 'add' | 'edit';
  open: boolean;
  basicForm: FormInstance;
  groupOptions: { value: string; label: string }[];
  onOk: () => void;
  onCancel: () => void;
}

export function BasicInfoModal({ basicMode, open, basicForm, groupOptions, onOk, onCancel }: BasicInfoModalProps) {
  return (
    <Modal
      title={basicMode === 'add' ? "新增实体类型基本信息" : "修改实体类型基本信息"}
      open={open}
      onOk={onOk}
      onCancel={onCancel}
      width={820}
      okText="确定"
      cancelText="取消"
      destroyOnClose
    >
      <Form
        form={basicForm}
        layout="horizontal"
        labelCol={{ flex: '96px' }}
        wrapperCol={{ flex: 1 }}
        colon={false}
      >
        <Form.Item name="management_group" label="所属图谱分组" rules={[{ required: true, message: '请选择所属图谱分组' }]}>
          <Select options={groupOptions} />
        </Form.Item>
        <Row gutter={24}>
          <Col span={12}>
            <Form.Item name="name" label="实体名称" rules={[{ required: true }]}>
              <Input placeholder="如：疾病（无需添加后缀）" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="code" label="实体编号" rules={[{ required: true }]}>
              <Input placeholder="如：Disease" />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={24}>
          <Col span={12}>
            <Form.Item
              name="order"
              label="排序"
              tooltip="数字越小越靠前；留空则排在最后。"
            >
              <InputNumber min={0} step={10} placeholder="如 1000" style={{ width: '100%' }} />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="remark" label="备注">
          <Input.TextArea
            rows={4}
            maxLength={500}
            showCount
            placeholder="补充说明，如模板编号、用途、口径（可选）"
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
