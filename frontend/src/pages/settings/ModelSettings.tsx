import { Button, Card, Divider, Form, Input, InputNumber, Select, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getLLMConfigs, saveLLMConfigs } from '../../api/sysConfig';

const LLM_BASE_FIELDS = [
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

  const loadConfigs = () => {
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
  };

  useEffect(() => {
    loadConfigs();
  }, []);

  const handleSaveLLM = async () => {
    setSavingLlm(true);
    try {
      const values = await llmForm.validateFields();
      const configs: Record<string, string> = {};
      
      const allKeys = [
        ...LLM_BASE_FIELDS.map((f) => f.key),
        'llm_min_evidence_coverage',
        'llm_min_quality_score',
        'llm_entity_identify_mode',
        'llm_extract_max_tokens',
        'llm_retrieval_group_fields',
      ];

      for (const key of allKeys) {
        if (values[key] !== undefined && values[key] !== null) {
          configs[key] = String(values[key]).trim();
        }
      }

      await saveLLMConfigs(configs);
      message.success('模型与抽取配置保存成功');
      loadConfigs();
    } catch {
      message.error('保存失败');
    } finally {
      setSavingLlm(false);
    }
  };

  return (
    <div style={{ maxWidth: 900 }}>
      {showTitle && <Typography.Title level={3}>模型与抽取配置</Typography.Title>}
      <Card style={{ marginTop: showTitle ? 16 : 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
          <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
            配置文档抽取使用的 LLM API、模型选型、质量门禁与抽取参数。修改后即时生效。
          </Typography.Paragraph>
          <Button type="primary" loading={savingLlm} onClick={handleSaveLLM}>保存配置</Button>
        </div>

        <Form form={llmForm} layout="vertical">
          <Typography.Title level={5} style={{ marginTop: 0, marginBottom: 12 }}>
            🤖 模型连接与服务
          </Typography.Title>
          {LLM_BASE_FIELDS.map((field) => {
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

          <Divider style={{ margin: '24px 0 16px' }} />

          <Typography.Title level={5} style={{ marginBottom: 12 }}>
            🛡️ 抽取质量门禁与策略调优
          </Typography.Title>

          <Form.Item
            name="llm_entity_identify_mode"
            label="实体识别与抽取模式"
            extra="推荐使用智能自适应模式：系统根据文档篇章结构（单病种指南 vs 多项目汇编手册）自适应决定抽取策略"
          >
            <Select
              placeholder={effectiveLlm.llm_entity_identify_mode ? `当前生效: ${effectiveLlm.llm_entity_identify_mode}` : '默认: auto'}
              options={[
                { value: 'auto', label: '🤖 智能自适应模式（推荐，自动识别指南/手册并选择最优策略）' },
                { value: 'core_only', label: '🎯 核心聚焦模式（仅提取文档重点阐述的 1~3 个主要主体）' },
                { value: 'all', label: '🌐 全量召回模式（提取文档中出现的所有实体）' },
              ]}
              allowClear
            />
          </Form.Item>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="llm_min_evidence_coverage"
              label="前置证据覆盖率门禁 (0.0 ~ 1.0)"
              extra="低于此覆盖率的实体跳过 LLM 调用，0 次组抽取（推荐 0.6 ~ 0.75）"
            >
              <Input placeholder={effectiveLlm.llm_min_evidence_coverage ? `当前生效: ${effectiveLlm.llm_min_evidence_coverage}` : '默认: 0.6'} />
            </Form.Item>

            <Form.Item
              name="llm_min_quality_score"
              label="落库质量分下限 (0.0 ~ 1.0)"
              extra="抽取完成后最终填充率低于此值不入审核队列（推荐 0.6 ~ 0.7）"
            >
              <Input placeholder={effectiveLlm.llm_min_quality_score ? `当前生效: ${effectiveLlm.llm_min_quality_score}` : '默认: 0.6'} />
            </Form.Item>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="llm_extract_max_tokens"
              label="单次抽取最大 Token 预算"
              extra="单次大模型输出上限，防止长正文被截断（推荐 4096）"
            >
              <Input placeholder={effectiveLlm.llm_extract_max_tokens ? `当前生效: ${effectiveLlm.llm_extract_max_tokens}` : '默认: 4096'} />
            </Form.Item>

            <Form.Item
              name="llm_retrieval_group_fields"
              label="单次抽取字段分组数"
              extra="每次请求包含的字段数量，3~4 可降低单次响应体积（推荐 4）"
            >
              <Input placeholder={effectiveLlm.llm_retrieval_group_fields ? `当前生效: ${effectiveLlm.llm_retrieval_group_fields}` : '默认: 4'} />
            </Form.Item>
          </div>
        </Form>
      </Card>
    </div>
  );
}
