import { Button, Card, Form, Input, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getLLMConfigs, saveLLMConfigs } from '../../api/sysConfig';
import { getConfig } from '../../api/config';

const LLM_FIELDS = [
  { key: 'llm_api_url', label: 'LLM API URL', type: 'input', placeholder: '例如: https://api.openai.com/v1/chat/completions' },
  { key: 'llm_api_key', label: 'LLM API Key', type: 'input', placeholder: 'sk-...' },
  { key: 'llm_model', label: '主抽取模型', type: 'input', placeholder: '填写服务商提供的模型 ID' },
  { key: 'llm_repair_model', label: 'JSON 修复模型（可选）', type: 'input', placeholder: '留空时使用主抽取模型重试' },
  { key: 'llm_model_light', label: '轻量增强模型（可选）', type: 'input', placeholder: '标题结构复核与查询词扩展；留空则跳过增强' },
];

export function ModelSettings({ showTitle = false }: { showTitle?: boolean }) {
  const [llmForm] = Form.useForm();
  const [savingLlm, setSavingLlm] = useState(false);
  const [effectiveLlm, setEffectiveLlm] = useState<Record<string, string>>({});

  useEffect(() => {
    getLLMConfigs().then((data) => {
      const merged: Record<string, string> = { ...data.effective };
      for (const key of Object.keys(data.configs)) {
        if (data.configs[key]) {
          merged[key] = data.configs[key];
        }
      }
      llmForm.setFieldsValue(merged);
      setEffectiveLlm(data.effective);
    }).catch(() => message.error('模型配置读取失败'));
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
      
      // Refresh to ensure we get updated effective
      const data = await getLLMConfigs();
      const merged: Record<string, string> = { ...data.effective };
      for (const key of Object.keys(data.configs)) {
        if (data.configs[key]) {
          merged[key] = data.configs[key];
        }
      }
      llmForm.setFieldsValue(merged);
      setEffectiveLlm(data.effective);
    } catch {
      message.error('保存失败');
    } finally {
      setSavingLlm(false);
    }
  };

  return (
    <div style={{ maxWidth: 900 }}>
      {showTitle && <Typography.Title level={3}>模型配置</Typography.Title>}
      <Card style={{ marginTop: showTitle ? 16 : 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
          <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
            配置文档抽取使用的 LLM API、主模型和可选的 JSON 修复模型。
          </Typography.Paragraph>
          <Button type="primary" loading={savingLlm} onClick={handleSaveLLM}>保存配置</Button>
        </div>
        <Form form={llmForm} layout="vertical">
          {LLM_FIELDS.map((field) => {
            const effectiveVal = effectiveLlm[field.key];
            const displayPlaceholder = effectiveVal ? `当前生效: ${effectiveVal}` : field.placeholder;

            return (
              <Form.Item key={field.key} name={field.key} label={field.label}>
                {field.key === 'llm_api_key' ? (
                  <Input.Password placeholder={displayPlaceholder} />
                ) : (
                  <Input placeholder={displayPlaceholder} />
                )}
              </Form.Item>
            );
          })}
        </Form>
      </Card>
    </div>
  );
}
