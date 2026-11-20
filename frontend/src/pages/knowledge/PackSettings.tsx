import { BookOutlined, SettingOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Descriptions, Empty, Form, Input, Select, Space, Spin, Tabs, Typography, message } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  getTemplateGroupReadiness,
  listKnowledgeTemplates,
  updateTemplateGroup,
  type GraphTemplateGroup,
  type KnowledgeTemplate,
  type PackReadiness,
} from '../../api/knowledge';
import { DictManager } from '../settings/DictManager';

/**
 * 图谱知识模板设置：选中模板类型时展示。
 * Tab1 模板配置：默认抽取模板 + 字典知识数据就绪度；Tab2 字典数据（导入/浏览）。
 * 「公共」纯编辑分组（无字典域）只显示提示。
 */
export function PackSettings({
  group,
  onSaved,
}: {
  group: GraphTemplateGroup;
  onSaved: (group: GraphTemplateGroup) => void;
}) {
  const [readiness, setReadiness] = useState<PackReadiness | null>(null);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm();

  const groupTemplates = useMemo(
    () => templates.filter((t) => {
      const classes = t.payload.node_classes as { classCode?: string }[] | undefined;
      const mgmt = t.payload.management_group;
      return mgmt === group.id || (!mgmt && classes?.[0]?.classCode && group.id === 'disease');
    }),
    [templates, group.id],
  );

  const load = () => {
    getTemplateGroupReadiness(group.id)
      .then(setReadiness)
      .catch(() => message.error('包就绪度读取失败'));
  };

  useEffect(() => {
    load();
    listKnowledgeTemplates('graph').then(setTemplates).catch(() => { /* 模板列表失败只影响默认模板选择 */ });
    form.setFieldsValue({
      default_template_id: group.default_template_id || undefined,
      description: group.description || '',
    });
  }, [group.id]);

  const isPlainGroup = group.categories.length === 0 && group.dict_sources.length === 0;

  const save = async () => {
    const values = await form.validateFields();
    setSaving(true);
    try {
      const saved = await updateTemplateGroup(group.id, {
        categories: group.categories,
        dict_sources: group.dict_sources,
        default_template_id: values.default_template_id || '',
        description: values.description || '',
      });
      onSaved(saved);
      message.success('模板配置已保存');
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'response' in err) {
        const resp = err.response;
        if (resp && typeof resp === 'object' && 'data' in resp) {
          const data = resp.data;
          if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') {
            message.error(data.detail);
            return;
          }
        }
      }
      message.error('保存失败');
    } finally {
      setSaving(false);
    }
  };

  if (isPlainGroup) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%' }}>
        <Empty description={<><Typography.Text strong>{group.name}</Typography.Text><br />纯编辑分组：不绑定字典域，模板归属仅用于组织编辑器。</>} />
      </div>
    );
  }

  const notReady = readiness?.categories.filter((c) => !c.ready) ?? [];
  const notImported = readiness?.sources.filter((s) => !s.imported) ?? [];

  return (
    <div style={{ height: '100%', overflowY: 'auto', padding: '16px 24px' }}>
      <Tabs
        items={[
          {
            key: 'config',
            label: <span><SettingOutlined /> 模板配置</span>,
            children: (
              <Card size="small" title={`「${group.name}」图谱知识模板`} extra={<Button type="primary" loading={saving} onClick={save}>保存</Button>}>
                {group.description ? <Typography.Paragraph type="secondary">{group.description}</Typography.Paragraph> : null}
                {notReady.length > 0 ? (
                  <Alert
                    type={notImported.length > 0 ? 'warning' : 'info'}
                    showIcon
                    style={{ marginBottom: 16 }}
                    message={notImported.length > 0 ? `${notImported.length} 个字典源未导入：未导入时抽取照常执行，但节点会因挂不上码整批 pending（basis_no_dict_code）` : '全部字典源已导入'}
                    description={notImported.map((s) => s.label).join('、') || undefined}
                  />
                ) : null}
                <Form form={form} layout="vertical" style={{ maxWidth: 520 }}>
                  <Form.Item
                    name="default_template_id"
                    label="默认抽取模型（抽取选知识模板时使用；类型闭包自动带出关联类）"
                    extra="文档页抽取弹窗选知识模板即用此模型，无需再选具体模板"
                  >
                    <Select
                      allowClear
                      placeholder="选择本包内的图谱模板"
                      options={groupTemplates.map((t) => ({ value: t.id, label: t.name }))}
                    />
                  </Form.Item>
                  <Form.Item name="description" label="类型说明">
                    <Input.TextArea rows={2} maxLength={200} placeholder="该包的用途说明" />
                  </Form.Item>
                </Form>
                {readiness ? (
                  <Descriptions title="字典知识数据就绪度" size="small" bordered column={3} style={{ marginTop: 8 }}>
                    {readiness.categories.map((c) => (
                      <Descriptions.Item key={c.category} label={c.category}>
                        {c.ready ? <Typography.Text type="success">{c.rows} 词条</Typography.Text> : <Typography.Text type="warning">未导入</Typography.Text>}
                      </Descriptions.Item>
                    ))}
                  </Descriptions>
                ) : <Spin />}
              </Card>
            ),
          },
          {
            key: 'dict',
            label: <span><BookOutlined /> 字典数据</span>,
            children: <DictManager sourceCodes={group.dict_sources} />,
          },
        ]}
      />
    </div>
  );
}
