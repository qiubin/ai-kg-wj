import { Button, Card, Divider, Form, Input, Select, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { getLLMConfigs, saveLLMConfigs } from '../../api/sysConfig';

const LLM_BASE_FIELDS = [
  { key: 'llm_api_url', label: 'LLM API URL', type: 'input', placeholder: '例如: https://api.openai.com/v1/chat/completions' },
  { key: 'llm_api_key', label: 'LLM API Key', type: 'input', placeholder: 'sk-...' },
  { key: 'llm_model', label: '主抽取模型', type: 'input', placeholder: '填写服务商提供的模型 ID' },
  { key: 'llm_repair_model', label: 'JSON 修复模型（可选）', type: 'input', placeholder: '留空时使用主抽取模型重试' },
  { key: 'llm_model_light', label: '轻量增强模型（可选）', type: 'input', placeholder: '标题结构复核与查询词扩展；留空则跳过增强' },
];

const ALL_KEYS = [
  ...LLM_BASE_FIELDS.map((f) => f.key),
  // 共用抽取策略（知识与图谱共享）
  'llm_entity_identify_mode',
  'llm_extract_max_tokens',
  'llm_retrieval_group_fields',
  // 知识抽取门禁（仅知识链路生效）
  'llm_min_evidence_coverage',
  'llm_min_quality_score',
  // 图谱召回（候选预算与分章节限额）
  'graph_section_candidate_limit',
  'graph_candidate_budget',
  // 图谱质量门禁（仅图谱链路生效）
  'graph_min_evidence_coverage',
  'graph_min_node_quality',
  'graph_reject_node_quality',
  'graph_min_relation_quality',
  'graph_allow_orphan_nodes',
  'graph_purge_low_score',
  'graph_relation_candidates_enabled',
  'graph_relation_candidate_max',
  'graph_relation_verify_batch',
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

      for (const key of ALL_KEYS) {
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

  const ph = (key: string, fallback: string) =>
    effectiveLlm[key] ? `当前生效: ${effectiveLlm[key]}` : fallback;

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
            ⚙️ 共用抽取策略（知识与图谱共享）
          </Typography.Title>

          <Form.Item
            name="llm_entity_identify_mode"
            label="实体识别与抽取模式"
            extra="推荐使用智能自适应模式：系统根据文档篇章结构（单病种指南 vs 多项目汇编手册）自适应决定抽取策略"
          >
            <Select
              placeholder={ph('llm_entity_identify_mode', '默认: auto')}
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
              name="llm_extract_max_tokens"
              label="单次抽取最大 Token 预算"
              extra="单次大模型输出上限，防止长正文被截断（推荐 4096）"
            >
              <Input placeholder={ph('llm_extract_max_tokens', '默认: 4096')} />
            </Form.Item>

            <Form.Item
              name="llm_retrieval_group_fields"
              label="单次抽取字段分组数"
              extra="每次请求包含的字段数量，3~4 可降低单次响应体积（推荐 4）"
            >
              <Input placeholder={ph('llm_retrieval_group_fields', '默认: 4')} />
            </Form.Item>
          </div>

          <Divider style={{ margin: '24px 0 16px' }} />

          <Typography.Title level={5} style={{ marginBottom: 12 }}>
            📚 知识抽取门禁（仅知识链路生效）
          </Typography.Title>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="llm_min_evidence_coverage"
              label="前置证据覆盖率门禁 (0.0 ~ 1.0)"
              extra="低于此覆盖率的实体跳过 LLM 调用，0 次组抽取（推荐 0.6 ~ 0.75）"
            >
              <Input placeholder={ph('llm_min_evidence_coverage', '默认: 0.6')} />
            </Form.Item>

            <Form.Item
              name="llm_min_quality_score"
              label="落库质量分下限 (0.0 ~ 1.0)"
              extra="抽取完成后最终填充率低于此值不入审核队列（推荐 0.6 ~ 0.7）"
            >
              <Input placeholder={ph('llm_min_quality_score', '默认: 0.6')} />
            </Form.Item>
          </div>

          <Divider style={{ margin: '24px 0 16px' }} />

          <Typography.Title level={5} style={{ marginBottom: 12 }}>
            🕸️ 图谱召回与质量门禁（仅图谱链路生效）
          </Typography.Title>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="graph_section_candidate_limit"
              label="分章节候选限额"
              extra="单个章节识别候选数上限，成本保险丝（推荐 40）"
            >
              <Input placeholder={ph('graph_section_candidate_limit', '默认: 40')} />
            </Form.Item>

            <Form.Item
              name="graph_candidate_budget"
              label="全局候选预算"
              extra="去重评分后的全局候选上限；0 = 不设固定上限（推荐 0，由章节限额+并发兜底）"
            >
              <Input placeholder={ph('graph_candidate_budget', '默认: 0（不限量）')} />
            </Form.Item>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="graph_min_evidence_coverage"
              label="图谱前置证据覆盖率门禁 (0.0 ~ 1.0)"
              extra="候选实体证据覆盖率低于此值不进入抽取（推荐 0.2 ~ 0.3）"
            >
              <Input placeholder={ph('graph_min_evidence_coverage', '默认: 0.2')} />
            </Form.Item>

            <Form.Item
              name="graph_min_node_quality"
              label="节点 active 质量分下限 (0.0 ~ 1.0)"
              extra="质量分达标才直接生效，低于则进入待审核（推荐 0.6）"
            >
              <Input placeholder={ph('graph_min_node_quality', '默认: 0.6')} />
            </Form.Item>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="graph_reject_node_quality"
              label="节点拒绝质量分下限 (0.0 ~ 1.0)"
              extra="低于此值的节点直接拒绝入库（推荐 0.3）"
            >
              <Input placeholder={ph('graph_reject_node_quality', '默认: 0.3')} />
            </Form.Item>

            <Form.Item
              name="graph_min_relation_quality"
              label="关系质量分下限 (0.0 ~ 1.0)"
              extra="端点存在性+类型合法性+方向正确性综合评分，低于则拒绝（推荐 0.5）"
            >
              <Input placeholder={ph('graph_min_relation_quality', '默认: 0.5')} />
            </Form.Item>
          </div>

          <Form.Item
            name="graph_allow_orphan_nodes"
            label="孤立节点策略"
            extra="无关系的节点允许以待审核状态保留，还是直接拒绝"
          >
            <Select
              placeholder={ph('graph_allow_orphan_nodes', '默认: true')}
              options={[
                { value: 'true', label: '允许进入待审核（推荐，保留人工复核机会）' },
                { value: 'false', label: '直接拒绝' },
              ]}
              allowClear
            />
          </Form.Item>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="graph_purge_low_score"
              label="低分数据物理清除"
              extra="落库后删除未达标（pending/rejected）行，库内只保留高分 active 数据（推荐开启）"
            >
              <Select
                placeholder={ph('graph_purge_low_score', '默认: true')}
                options={[
                  { value: 'true', label: '开启（只保留高分数据）' },
                  { value: 'false', label: '关闭（保留待审核行）' },
                ]}
                allowClear
              />
            </Form.Item>

            <Form.Item
              name="graph_relation_candidates_enabled"
              label="关系候选独立步骤"
              extra="本地按共现+类型闭包生成关系候选，LLM 只做确认，压减方向/类型错配（推荐开启）"
            >
              <Select
                placeholder={ph('graph_relation_candidates_enabled', '默认: true')}
                options={[
                  { value: 'true', label: '开启（推荐）' },
                  { value: 'false', label: '关闭（仅实体批抽取顺带关系）' },
                ]}
                allowClear
              />
            </Form.Item>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="graph_relation_candidate_max"
              label="关系候选上限"
              extra="单文档进入 LLM 验证的关系候选数上限，成本保险丝（推荐 80）"
            >
              <Input placeholder={ph('graph_relation_candidate_max', '默认: 80')} />
            </Form.Item>

            <Form.Item
              name="graph_relation_verify_batch"
              label="关系验证批大小"
              extra="单次验证调用包含的候选数（推荐 12）"
            >
              <Input placeholder={ph('graph_relation_verify_batch', '默认: 12')} />
            </Form.Item>
          </div>
        </Form>
      </Card>
    </div>
  );
}
