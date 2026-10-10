import { ApiOutlined, ReloadOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { AutoComplete, Button, Card, Collapse, Divider, Form, Input, Select, Space, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import {
  LLMApiFormatOption,
  getLLMConfigs,
  listLLMModels,
  saveLLMConfigs,
  testLLMConnection,
} from '../../api/sysConfig';

// 角色模型（同一份通用连接上的模型选型）
const ROLE_FIELDS: { key: string; label: string; extra: string }[] = [
  { key: 'llm_model', label: '抽取模型', extra: '文档结构化抽取与图谱生成使用的主模型' },
  { key: 'llm_model_light', label: '轻量增强模型（可选）', extra: '标题结构复核、查询词扩写与图谱实体识别；留空则跳过这些增强步骤' },
];

// 连接参数键（探测/测试时直接取表单实时值，无需先保存）
const CONNECTION_KEYS = ['llm_api_url', 'llm_api_key', 'llm_api_format'];

// 抽取策略与质量门禁（保持原有键名，走 sys_configs 覆盖 env）
const TUNING_KEYS = [
  'llm_entity_identify_mode',
  'llm_extract_max_tokens',
  'llm_retrieval_group_fields',
  'llm_min_evidence_coverage',
  'llm_min_quality_score',
  'graph_section_candidate_limit',
  'graph_candidate_budget',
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

const ALL_KEYS = [
  ...CONNECTION_KEYS,
  ...ROLE_FIELDS.map((f) => f.key),
  'llm_thinking_disabled_models',
  ...TUNING_KEYS,
];

export function ModelSettings({ showTitle = false }: { showTitle?: boolean }) {
  const [llmForm] = Form.useForm();
  const [apiFormats, setApiFormats] = useState<LLMApiFormatOption[]>([]);
  const [modelOptions, setModelOptions] = useState<{ value: string }[]>([]);
  const [effectiveLlm, setEffectiveLlm] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [savingLlm, setSavingLlm] = useState(false);
  const [busy, setBusy] = useState<'probe' | 'test' | undefined>(undefined);
  const [testedEndpoint, setTestedEndpoint] = useState('');

  const loadConfigs = () => {
    setLoading(true);
    getLLMConfigs()
      .then((data) => {
        const merged: Record<string, string> = { ...data.effective };
        for (const key of Object.keys(data.configs)) {
          if (data.configs[key]) {
            merged[key] = data.configs[key];
          }
        }
        llmForm.setFieldsValue(merged);
        setEffectiveLlm(data.effective);
        setApiFormats(data.api_formats || []);
      })
      .catch(() => message.error('模型配置读取失败'))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    loadConfigs();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const connectionValues = () => {
    const raw = llmForm.getFieldsValue(CONNECTION_KEYS);
    return {
      llm_api_url: String(raw.llm_api_url ?? '').trim(),
      llm_api_key: String(raw.llm_api_key ?? '').trim(),
      llm_api_format: String(raw.llm_api_format ?? 'openai').trim() || 'openai',
    };
  };

  const handleProbeModels = async () => {
    const conn = connectionValues();
    if (!conn.llm_api_url) {
      message.warning('请先填写 Base URL');
      return;
    }
    setBusy('probe');
    try {
      const res = await listLLMModels(conn);
      if (res.success && res.models) {
        setModelOptions(res.models.map((m) => ({ value: m })));
        message.success(`已获取 ${res.models.length} 个模型，可在下方模型选择框中选择`);
      } else {
        message.error(res.message || '获取模型列表失败');
      }
    } catch {
      message.error('获取模型列表失败');
    } finally {
      setBusy(undefined);
    }
  };

  const handleTestConnection = async () => {
    const conn = connectionValues();
    if (!conn.llm_api_url) {
      message.warning('请先填写 Base URL');
      return;
    }
    const model = String(llmForm.getFieldValue('llm_model') ?? '').trim();
    if (!model) {
      message.warning('请先填写主抽取模型');
      return;
    }
    setBusy('test');
    try {
      const res = await testLLMConnection(conn, model);
      setTestedEndpoint(res.endpoint || '');
      if (res.success) {
        message.success(`连接成功（${res.api_format} · ${res.model} · ${res.latency_ms}ms）`);
      } else {
        message.error(res.message || '连接失败');
      }
    } catch {
      message.error('连接测试失败');
    } finally {
      setBusy(undefined);
    }
  };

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
    <div style={{ maxWidth: 960 }}>
      {showTitle && <Typography.Title level={3}>模型与抽取配置</Typography.Title>}
      <Card style={{ marginTop: showTitle ? 16 : 0 }} loading={loading}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, gap: 12 }}>
          <Typography.Paragraph type="secondary" style={{ margin: 0 }}>
            配置通用 LLM 接入（Base URL / API 格式 / Key）与模型选型。修改保存后即时生效。
          </Typography.Paragraph>
          <Space>
            <Button icon={<ReloadOutlined />} onClick={loadConfigs}>
              刷新
            </Button>
            <Button type="primary" loading={savingLlm} onClick={handleSaveLLM}>
              保存配置
            </Button>
          </Space>
        </div>

        <Form form={llmForm} layout="vertical">
          <Typography.Title level={5} style={{ marginTop: 0, marginBottom: 12 }}>
            <ApiOutlined /> 模型连接与服务
          </Typography.Title>

          <Form.Item
            name="llm_api_url"
            label="Base URL"
            extra="填服务地址即可（如 http://192.168.3.77:13000、https://api.deepseek.com/v1、https://ark.cn-beijing.volces.com/api/coding/v3），系统按 API 格式自动拼接端点；也可直接粘贴完整端点。点「测试连接」可看到实际请求地址"
          >
            <Input placeholder={ph('llm_api_url', 'https://api.example.com/v1')} />
          </Form.Item>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item name="llm_api_format" label="API 格式" extra="接口协议，决定请求路径与报文结构">
              <Select
                placeholder={ph('llm_api_format', '默认: Chat Completions')}
                options={apiFormats.map((f) => ({ value: f.value, label: f.label }))}
                allowClear
              />
            </Form.Item>

            <Form.Item name="llm_api_key" label="API Key" extra="留空则不带鉴权头">
              <Input.Password placeholder={effectiveLlm.llm_api_key ? '当前已配置（输入可覆盖）' : 'sk-...'} />
            </Form.Item>
          </div>

          <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
            <Button loading={busy === 'probe'} onClick={handleProbeModels}>
              获取模型列表
            </Button>
            <Button icon={<ThunderboltOutlined />} loading={busy === 'test'} onClick={handleTestConnection}>
              测试连接
            </Button>
            <Typography.Text type="secondary" style={{ alignSelf: 'center' }}>
              使用上方实时填写的连接参数，无需先保存
            </Typography.Text>
          </div>

          {testedEndpoint && (
            <Typography.Paragraph type="secondary" style={{ marginBottom: 16, fontFamily: 'monospace', fontSize: 12 }}>
              实际请求：{testedEndpoint}
            </Typography.Paragraph>
          )}

          {ROLE_FIELDS.map((field) => (
            <Form.Item key={field.key} name={field.key} label={field.label} extra={field.extra}>
              <AutoComplete
                placeholder={ph(field.key, '填写服务商提供的模型 ID，或点「获取模型列表」后选择')}
                options={modelOptions}
                filterOption={(input, option) => String(option?.value ?? '').toLowerCase().includes(input.toLowerCase())}
              />
            </Form.Item>
          ))}

          <Form.Item
            name="llm_thinking_disabled_models"
            label="禁用思考的模型关键字"
            extra="逗号分隔、子串匹配。命中的模型会注入 thinking=disabled：思考型模型在抽取长提示时会先烧掉大量输出预算，导致 JSON 被截断且单次调用耗时上百秒。不要写入 gpt-/o 系列等 OpenAI 官方模型（会拒绝该参数）"
          >
            <Input placeholder={ph('llm_thinking_disabled_models', '默认: seed-2,deepseek,ark-code,glm,zhipu')} />
          </Form.Item>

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
              name="llm_max_input_chars"
              label="单次调用最大输入字符"
              extra="超过则分段并并行调用：调小 → 单次更快更不易截断，但调用次数变多；调大 → 调用少但单次输出长、易超生成上限（推荐 15000）"
            >
              <Input placeholder={ph('llm_max_input_chars', '默认: 15000')} />
            </Form.Item>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            <Form.Item
              name="llm_extract_max_concurrency"
              label="单文档 LLM 并发上限"
              extra="同时发出的抽取调用数，决定吞吐；遇 429 限流会自动降并发并逐步恢复（推荐 6 ~ 8）"
            >
              <Input placeholder={ph('llm_extract_max_concurrency', '默认: 8')} />
            </Form.Item>

            <Form.Item
              name="llm_retrieval_group_fields"
              label="单次抽取字段分组数"
              extra="每次请求包含的字段数量，3~4 可降低单次响应体积（推荐 4）"
            >
              <Input placeholder={ph('llm_retrieval_group_fields', '默认: 4')} />
            </Form.Item>
          </div>

          <Divider style={{ margin: '8px 0 16px' }} />

          {/* 低频旋钮收进折叠区：默认值适合绝大多数场景（历史配置里几乎没有
              偏离默认的自定义值），平铺只会把常用项挤到屏幕外。 */}
          <Collapse
            ghost
            items={[{
              key: 'advanced-extraction',
              label: '🧩 高级设置：速率/输出模式 · 知识与图谱质量门禁（默认值适用绝大多数场景，按需展开）',
              children: (
                <>
                  <Typography.Title level={5} style={{ marginBottom: 12 }}>
                    ⏱️ 速率与输出模式
                  </Typography.Title>

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
                    <Form.Item
                      name="llm_json_schema"
                      label="严格 Schema 输出 (response_format: json_schema)"
                      extra="默认关闭：JSON Schema 不随请求发送，仅在本地校验并过滤声明字段，最快。实测本项目网关不支持严格模式（返回 400 This response_format type is unavailable now），开启后系统会自动降级为 json_object 继续抽取 —— 因此不会更准，只会多一次失败往返；只有换用支持 strict 的供应商才有意义"
                    >
                      <Select
                        placeholder={ph('llm_json_schema', '默认: 关闭（推荐）')}
                        options={[
                          { value: 'false', label: '关闭（推荐：本地校验 + 字段过滤，最快）' },
                          { value: 'true', label: '开启（严格模式，可能显著变慢）' },
                        ]}
                        allowClear
                      />
                    </Form.Item>

                    <Form.Item
                      name="llm_disable_thinking"
                      label="对命中关键字的模型禁用思考"
                      extra="总开关。关闭后上方关键字表失效，思考型模型会先烧掉大量输出预算再作答（JSON 截断 + 单次上百秒）"
                    >
                      <Select
                        placeholder={ph('llm_disable_thinking', '默认: 开启（推荐）')}
                        options={[
                          { value: 'true', label: '开启（推荐：注入 thinking=disabled）' },
                          { value: 'false', label: '关闭（不禁用思考）' },
                        ]}
                        allowClear
                      />
                    </Form.Item>
                  </div>

                  <Form.Item
                    name="llm_extract_overlap"
                    label="分段重叠字符数"
                    extra="相邻段之间重叠的字符数，避免事实被切断；调大增加总输入量与耗时（推荐 2000）"
                  >
                    <Input placeholder={ph('llm_extract_overlap', '默认: 2000')} />
                  </Form.Item>

                  <Typography.Title level={5} style={{ margin: '16px 0 12px' }}>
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

                  <Typography.Title level={5} style={{ margin: '16px 0 12px' }}>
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
                </>
              ),
            }]}
          />
        </Form>
      </Card>
    </div>
  );
}
