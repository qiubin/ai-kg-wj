import { Button, Card, Form, Input, AutoComplete, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getLLMConfigs, saveLLMConfigs } from '../../api/sysConfig';
import { getConfig } from '../../api/config';

const MODEL_OPTIONS = [
  { value: 'doubao-seed-2.0-lite', label: 'doubao-seed-2.0-lite' },
  { value: 'glm-5.2', label: 'glm-5.2' },
  { value: 'kimi-k2.7-code', label: 'kimi-k2.7-code' },
  { value: 'deepseek-v4-pro', label: 'deepseek-v4-pro' },
  { value: 'minimax-m3', label: 'minimax-m3' },
  { value: 'doubao-seed-2.1-turbo', label: 'doubao-seed-2.1-turbo' },
  { value: 'deepseek-v4-flash', label: 'deepseek-v4-flash' },
  { value: 'ark-code-latest', label: 'ark-code-latest' }
];

const LLM_FIELDS = [
  { key: 'llm_api_url', label: 'LLM API URL', type: 'input', placeholder: '例如: https://api.openai.com/v1/chat/completions' },
  { key: 'llm_api_key', label: 'LLM API Key', type: 'input', placeholder: 'sk-...' },
  { key: 'llm_model', label: '模型', type: 'select', placeholder: '例如: ark-code-latest' },
];

export function ModelSettings() {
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
      <Typography.Title level={3}>模型配置</Typography.Title>
      <Card style={{ marginTop: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
          <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
            配置 LLM API 参数及各个任务环节使用的具体模型名称。表单中已为您自动填入当前底层正在生效的实际值。
          </Typography.Paragraph>
          <Button type="primary" loading={savingLlm} onClick={handleSaveLLM}>保存配置</Button>
        </div>
        <Form form={llmForm} layout="vertical">
          {LLM_FIELDS.map((field) => {
            const effectiveVal = effectiveLlm[field.key];
            const displayPlaceholder = effectiveVal ? `当前生效: ${effectiveVal}` : field.placeholder;

            return (
              <Form.Item key={field.key} name={field.key} label={field.label}>
                {field.type === 'select' ? (
                  <AutoComplete
                    placeholder={displayPlaceholder}
                    allowClear
                    options={MODEL_OPTIONS}
                    filterOption={(inputValue, option) =>
                      option!.value.toUpperCase().indexOf(inputValue.toUpperCase()) !== -1
                    }
                  />
                ) : field.key === 'llm_api_key' ? (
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
