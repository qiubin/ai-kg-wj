import { Modal, Select, Typography } from 'antd';
import type { PropertyDef } from './modelUtils';

interface AddPropertyModalProps {
  open: boolean;
  values: string[];
  propertyLibrary: PropertyDef[];
  onChange: (values: string[]) => void;
  onOk: () => void;
  onCancel: () => void;
}

/** 添加节点属性：多选现有定义，或输入新名称 */
export function AddPropertyModal({ open, values, propertyLibrary, onChange, onOk, onCancel }: AddPropertyModalProps) {
  return (
    <Modal
      title="添加节点属性"
      open={open}
      onOk={onOk}
      onCancel={onCancel}
      okText="添加"
      destroyOnClose
    >
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        可多选已有属性，也可直接输入新属性名称后回车。选中已有属性会自动回填编码和类型；
        新属性的编码留空，添加后在列表里补齐即可。
      </Typography.Paragraph>
      <Select
        mode="tags"
        style={{ width: '100%' }}
        value={values}
        onChange={(selected) => onChange(selected as string[])}
        options={propertyLibrary.map((item) => ({
          value: item.key,
          label: `${item.name}（${item.code || '无编码'}）`,
        }))}
        placeholder="选择已有属性，或输入新属性名称"
        tokenSeparators={[',', '，']}
        optionFilterProp="label"
      />
    </Modal>
  );
}

interface AddRelationModalProps {
  open: boolean;
  targets: string[];
  classOptions: { value: string; label: string }[];
  onChange: (values: string[]) => void;
  onOk: () => void;
  onCancel: () => void;
}

/** 添加节点关系：选择要关联的目标节点类型 */
export function AddRelationModal({ open, targets, classOptions, onChange, onOk, onCancel }: AddRelationModalProps) {
  return (
    <Modal
      title="添加节点关系"
      open={open}
      onOk={onOk}
      onCancel={onCancel}
      okText="添加"
      destroyOnClose
    >
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        选择要关联的节点类型（可多选）。关系名称默认取目标类名，编码按
        「当前类_HAS_目标类」生成，排序自动接在末尾；添加后仍可在表格里改名/改编码。
        已有该目标类型关系的关系会自动跳过。
      </Typography.Paragraph>
      <Select
        mode="multiple"
        style={{ width: '100%' }}
        value={targets}
        onChange={(selected) => onChange(selected as string[])}
        options={classOptions}
        placeholder="选择目标节点类型，如 Symptom / Drug / Check"
        optionFilterProp="label"
        allowClear
      />
    </Modal>
  );
}
