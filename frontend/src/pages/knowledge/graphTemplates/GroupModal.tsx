import { Form, Input, Modal, Select } from 'antd';
import type { FormInstance } from 'antd';
import { DICT_SOURCES } from '../../settings/DictManager';

interface GroupModalProps {
  groupModalMode: 'add' | 'edit' | null;
  groupForm: FormInstance;
  groupSaving: boolean;
  onOk: () => void;
  onCancel: () => void;
}

export function GroupModal({ groupModalMode, groupForm, groupSaving, onOk, onCancel }: GroupModalProps) {
  return (
    <Modal title={groupModalMode === 'edit' ? '修改知识模板' : '新增知识模板'} open={groupModalMode !== null}
      onOk={onOk} onCancel={onCancel} confirmLoading={groupSaving}
      okText="保存" cancelText="取消">
      <Form form={groupForm} layout="vertical">
        <Form.Item name="name" label="名称" rules={[{ required: true, whitespace: true, message: '请输入名称' }, { max: 40, message: '最多 40 个字符' }]}>
          <Input maxLength={40} placeholder="如：疾病、中医、康复" />
        </Form.Item>
        <Form.Item name="dict_sources" label="字典知识数据源（决定抽取挂码的字典域）">
          <Select
            mode="multiple"
            options={DICT_SOURCES.map(d => ({ value: d.code, label: d.label }))}
            placeholder="选择该知识模板绑定的业务库字典源"
            allowClear
            optionFilterProp="label"
          />
        </Form.Item>
        <Form.Item name="description" label="说明">
          <Input maxLength={200} placeholder="可选" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
