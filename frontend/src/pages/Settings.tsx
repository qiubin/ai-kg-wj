import { Button, Card, Descriptions, Form, Input, Typography, message, Tabs } from 'antd';
import { useEffect, useState } from 'react';
import { getConfig } from '../api/config';
import { getLLMConfigs, saveLLMConfigs } from '../api/sysConfig';
import { DatabaseExplorer } from './DatabaseExplorer';

const LLM_FIELDS = [
  { key: 'llm_api_url', label: 'LLM API URL', placeholder: '例如: https://api.openai.com/v1/chat/completions' },
  { key: 'llm_api_key', label: 'LLM API Key', placeholder: 'sk-...' },
  { key: 'llm_model', label: '默认模型 (llm_model)', placeholder: '例如: gpt-4o-mini' },
  { key: 'llm_model_qa', label: 'QA 问答模型 (llm_model_qa)', placeholder: '用于问答的模型名称' },
  { key: 'llm_model_code', label: '代码生成模型 (llm_model_code)', placeholder: '用于代码生成的模型名称' },
  { key: 'llm_model_light', label: '轻量处理模型 (llm_model_light)', placeholder: '用于简单处理、改写的模型' },
  { key: 'llm_model_extract', label: '抽取模型 (llm_model_extract)', placeholder: '用于复杂结构化抽取的模型' },
];

export function Settings() {
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [effectiveLlm, setEffectiveLlm] = useState<Record<string, string>>({});
  const [llmForm] = Form.useForm();
  const [savingLlm, setSavingLlm] = useState(false);

  useEffect(() => {
    getConfig().then(setConfig).catch(() => message.error('配置读取失败'));

    getLLMConfigs().then((data) => {
      // 合并数据库配置和生效配置，如果数据库没配，就显示生效的默认值
      const merged: Record<string, string> = { ...data.effective };
      for (const key of Object.keys(data.configs)) {
        if (data.configs[key]) {
          merged[key] = data.configs[key];
        }
      }
      llmForm.setFieldsValue(merged);
      setEffectiveLlm(data.effective);
    }).catch(() => { /* no configs yet */ });
  }, []);

  const handleSaveLLM = async () => {
    setSavingLlm(true);
    try {
      const values = await llmForm.validateFields();
      const configs: Record<string, string> = {};
      for (const field of LLM_FIELDS) {
        configs[field.key] = values[field.key]?.trim() || '';
      }
      await saveLLMConfigs(configs);
      message.success('模型配置保存成功');
      
      // Refresh current active config and effective config
      getConfig().then(setConfig);
      getLLMConfigs().then(data => setEffectiveLlm(data.effective));
    } catch {
      message.error('保存失败');
    } finally {
      setSavingLlm(false);
    }
  };

  const modelTab = (
    <Card style={{ maxWidth: 900, marginTop: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
        <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
          配置 LLM API 参数及各个任务环节使用的具体模型名称。表单中已为您自动填入当前底层正在生效的实际值。
        </Typography.Paragraph>
        <Button type="primary" loading={savingLlm} onClick={handleSaveLLM}>保存配置</Button>
      </div>
      <Form form={llmForm} layout="vertical">
        {LLM_FIELDS.map((field) => (
          <Form.Item key={field.key} name={field.key} label={field.label}>
            <Input placeholder={field.placeholder} />
          </Form.Item>
        ))}
      </Form>
    </Card>
  );

  const envTab = (
    <Card style={{ maxWidth: 900, marginTop: 16 }}>
      <Typography.Paragraph>
        后端复制 <Typography.Text code>backend/.env.example</Typography.Text> 为 <Typography.Text code>backend/.env</Typography.Text>。
        配置 <Typography.Text code>PARSER_API_URL</Typography.Text> 后会调用云端解析 API；不配置时使用本地 fallback，方便先跑通闭环。
      </Typography.Paragraph>
      <Typography.Paragraph>
        <Typography.Text code>LLM_API_URL</Typography.Text> 与 <Typography.Text code>EMBEDDING_API_URL</Typography.Text> 都是可选的；不配置时系统会使用本地抽取式回答和确定性 hash embedding。
      </Typography.Paragraph>

      <Card title="当前生效配置概览" style={{ marginTop: 16 }} size="small">
        <Descriptions bordered column={1} size="small">
          {Object.entries(config).map(([key, value]) => (
            <Descriptions.Item key={key} label={key}>{String(value)}</Descriptions.Item>
          ))}
        </Descriptions>
      </Card>
    </Card>
  );

  const dbTab = (
    <div style={{ marginTop: 16, height: 'calc(100vh - 160px)' }}>
      <DatabaseExplorer />
    </div>
  );

  const items = [
    { key: 'model', label: '模型配置', children: modelTab },
    { key: 'env', label: '系统与环境变量', children: envTab },
    { key: 'database', label: '表数据与查询', children: dbTab },
  ];

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <Typography.Title level={3}>系统设置</Typography.Title>
      <Tabs defaultActiveKey="model" items={items} style={{ flex: 1 }} />
    </div>
  );
}
