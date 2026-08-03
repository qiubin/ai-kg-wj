import { Button, Card, Descriptions, Form, Input, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getConfig } from '../api/config';
import { getPromptConfigs, savePromptConfigs } from '../api/prompts';

const PROMPT_FIELDS = [
  { key: 'knowledge_system', label: '知识抽取 - 系统指令', rows: 4 },
  { key: 'knowledge_instruction', label: '知识抽取 - 用户指令模板', rows: 4 },
  { key: 'graph_system', label: '图谱抽取 - 系统指令', rows: 4 },
  { key: 'graph_instruction', label: '图谱抽取 - 用户指令模板', rows: 4 },
];

export function Settings() {
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [promptForm] = Form.useForm();
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getConfig().then(setConfig).catch(() => message.error('配置读取失败'));
    getPromptConfigs().then((data) => {
      const values: Record<string, string> = {};
      for (const field of PROMPT_FIELDS) {
        values[field.key] = data[field.key]?.value || '';
      }
      promptForm.setFieldsValue(values);
    }).catch(() => { /* no configs yet */ });
  }, []);

  const handleSavePrompts = async () => {
    setSaving(true);
    try {
      const values = await promptForm.validateFields();
      // Only send non-empty values
      const configs: Record<string, string> = {};
      for (const field of PROMPT_FIELDS) {
        if (values[field.key]?.trim()) {
          configs[field.key] = values[field.key].trim();
        }
      }
      await savePromptConfigs(configs);
      message.success('提示词配置保存成功');
    } catch {
      message.error('保存失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ maxWidth: 900 }}>
      <Typography.Title level={3}>配置说明</Typography.Title>
      <Card title="当前后端配置">
        <Descriptions bordered column={1} size="small">
          {Object.entries(config).map(([key, value]) => (
            <Descriptions.Item key={key} label={key}>{String(value)}</Descriptions.Item>
          ))}
        </Descriptions>
      </Card>

      <Card title="全局提示词配置" style={{ marginTop: 16 }}
        extra={<Button type="primary" size="small" loading={saving} onClick={handleSavePrompts}>保存</Button>}
      >
        <Typography.Paragraph type="secondary">
          全局默认提示词用于所有模板。如果某个模板配置了自己的提示词，则优先使用模板级配置。
          留空表示使用系统内置默认值。
        </Typography.Paragraph>
        <Form form={promptForm} layout="vertical">
          {PROMPT_FIELDS.map((field) => (
            <Form.Item key={field.key} name={field.key} label={field.label}>
              <Input.TextArea rows={field.rows} placeholder="留空使用系统内置默认提示词" />
            </Form.Item>
          ))}
        </Form>
      </Card>

      <Card title="环境变量" style={{ marginTop: 16 }}>
        <Typography.Paragraph>
          后端复制 <Typography.Text code>backend/.env.example</Typography.Text> 为 <Typography.Text code>backend/.env</Typography.Text>。
          配置 <Typography.Text code>PARSER_API_URL</Typography.Text> 后会调用云端解析 API；不配置时使用本地 fallback，方便先跑通闭环。
        </Typography.Paragraph>
        <Typography.Paragraph>
          <Typography.Text code>LLM_API_URL</Typography.Text> 与 <Typography.Text code>EMBEDDING_API_URL</Typography.Text> 都是可选的；不配置时系统会使用本地抽取式回答和确定性 hash embedding。
        </Typography.Paragraph>
      </Card>
    </div>
  );
}
