import { Checkbox, Form, Input, Modal, Select, Switch } from 'antd';
import { Link } from 'react-router-dom';
import './groupModal.css';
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
      title={groupModalMode === 'edit' ? '配置图谱分组' : '新建图谱分组'}
      open={groupModalMode !== null}
      onOk={onOk}
      onCancel={onCancel}
      confirmLoading={groupSaving}
      okText="保存"
      cancelText="取消"
      width={1040}
      className="pack-config-modal"
      centered
      styles={{ body: { maxHeight: 'calc(100dvh - 180px)', overflowY: 'auto', paddingRight: 4 } }}
      destroyOnClose
    >
      <Form form={groupForm} layout="vertical">
        <p className="pack-config-intro">配置此图谱分组的抽取入口、字典范围和规则用途。</p>
        <section className="pack-config-section">
          <h3>基本信息</h3>
          <div className="pack-config-basics">
        <Form.Item
          name="name"
          label="图谱分组名称"
          rules={[
            { required: true, whitespace: true, message: '请输入图谱分组名称' },
            { max: 40, message: '最多 40 个字符' },
          ]}
        >
          <Input maxLength={40} placeholder="如：疾病图谱分组、中医图谱分组、康复图谱分组" />
        </Form.Item>

        <Form.Item
          name="default_template_id"
          label="默认起始实体"
          tooltip="文档按此图谱分组抽取时，系统从此实体类型出发，沿关系展开关联实体类型。"
        >
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            options={templateOptions}
            placeholder="选择默认实体类型（如 疾病 / 中药处方）"
          />
        </Form.Item>

          </div>
        </section>
        <div className="pack-config-columns">
        <section className="pack-config-section">
          <h3>抽取与字典</h3>
        <Form.Item
          name="dict_sources"
          label="业务库字典源"
          extra="抽取时仅允许在所选源对应的字典类别内挂码，防止中西医跨字典串码。"
        >
          <Select
            mode="multiple"
            showSearch
            options={sourceOptions}
            placeholder="选择此图谱分组使用的业务库字典/知识源"
            allowClear
            optionFilterProp="label"
          />
        </Form.Item>

        <Form.Item
          name="include_exam_basis"
          label="启用本地检查所见词典"
          valuePropName="checked"
          extra="将抽取到的检查所见匹配到本地标准词典。"
        >
          <Switch />
        </Form.Item>
        </section>
        <section className="pack-config-section">
          <h3>规则生成</h3>
          <Form.Item
            name="enabled_rule_categories"
            label="启用的规则类型"
            extra="不勾选时，此图谱分组仅抽取图谱知识，不生成这两类规则。"
          >
            <Checkbox.Group className="pack-rule-options">
              <Checkbox value="suspected">疑似疾病规则</Checkbox>
              <Checkbox value="differential">鉴别诊断规则</Checkbox>
            </Checkbox.Group>
          </Form.Item>
          <div className="pack-config-note">
            仅影响后续自动生成和手工组装规则的可用证据，不改变图谱抽取范围，也不删除已有规则。
          </div>
          <p className="pack-config-rule-link">各类规则的证据来源在 <Link to="/rules/categories" onClick={onCancel}>规则配置</Link> 中维护。</p>
        </section>
        </div>

        <Form.Item name="description" label="说明">
          <Input.TextArea rows={2} maxLength={200} showCount placeholder="可选：说明适用文献范围、抽取口径" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
