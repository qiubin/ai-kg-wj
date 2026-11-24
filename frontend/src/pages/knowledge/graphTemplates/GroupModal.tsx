import { Form, Input, Modal, Select, Switch } from 'antd';
import type { FormInstance } from 'antd';
import type { DictSourceMeta, KnowledgeTemplate } from '../../../api/knowledge';
import { DICT_SOURCES } from '../../settings/DictManager';
import { stripModelSuffix } from './modelUtils';

interface GroupModalProps {
  groupModalMode: 'add' | 'edit' | null;
  groupForm: FormInstance;
  groupSaving: boolean;
  templates: KnowledgeTemplate[];
  sources?: DictSourceMeta[];
  onOk: () => void;
  onCancel: () => void;
}

export function GroupModal({
  groupModalMode,
  groupForm,
  groupSaving,
  templates,
  sources,
  onOk,
  onCancel,
}: GroupModalProps) {
  const sourceOptions = (sources?.length
    ? sources.map((s) => ({
        value: s.code,
        label: `${s.label}（${s.display_table || s.table}）`,
      }))
    : DICT_SOURCES.map((d) => ({
        value: d.code,
        label: `${d.label}（${d.table}）`,
      })));

  const templateOptions = templates.map((t) => {
    const nc = Array.isArray((t.payload as any)?.node_classes) ? (t.payload as any).node_classes[0] : null;
    const code = nc?.classCode || nc?.class_code || '';
    const relCount = Array.isArray((t.payload as any)?.relation_templates)
      ? (t.payload as any).relation_templates.length
      : 0;
    return {
      value: t.id,
      label: `${stripModelSuffix(t.name)}${code ? ` (${code})` : ''} · ${relCount} 出边`,
    };
  });

  return (
    <Modal
      title={groupModalMode === 'edit' ? '配置知识包' : '新建知识包'}
      open={groupModalMode !== null}
      onOk={onOk}
      onCancel={onCancel}
      confirmLoading={groupSaving}
      okText="保存"
      cancelText="取消"
      width={600}
      destroyOnClose
    >
      <Form form={groupForm} layout="vertical">
        <Form.Item
          name="name"
          label="知识包名称"
          rules={[
            { required: true, whitespace: true, message: '请输入知识包名称' },
            { max: 40, message: '最多 40 个字符' },
          ]}
        >
          <Input maxLength={40} placeholder="如：西医-疾病知识包、中医-方剂知识包、康复专科" />
        </Form.Item>

        <Form.Item
          name="default_template_id"
          label="默认抽取入口模型"
          tooltip="文档按此知识包抽取时，系统从此模型出发并按关系自动闭包展开全部关联类。"
        >
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            options={templateOptions}
            placeholder="选择默认图谱模型（如 疾病 / 中药处方）"
          />
        </Form.Item>

        <Form.Item
          name="dict_sources"
          label="业务库字典源（决定本包可导入的字典与 AC 自动机白名单）"
          extra="抽取时仅允许在所选源对应的字典类别内挂码，防止中西医跨字典串码。"
        >
          <Select
            mode="multiple"
            options={sourceOptions}
            placeholder="选择该知识包绑定的业务库字典/知识源"
            allowClear
            optionFilterProp="label"
          />
        </Form.Item>

        <Form.Item
          name="include_exam_basis"
          label="启用本地检查所见词典（exam_basis）"
          valuePropName="checked"
          extra="开启后本包抽取 ExamBasis 检查依据节点时启用本地所见标准词典归一化与码域闸。"
        >
          <Switch />
        </Form.Item>

        <Form.Item name="description" label="说明">
          <Input.TextArea rows={2} maxLength={200} placeholder="可选：说明适用文献范围、抽取口径" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
