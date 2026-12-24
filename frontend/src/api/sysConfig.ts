import { api } from './client';

export interface LLMApiFormatOption {
  value: string;
  label: string;
}

export interface LLMConfigs {
  configs: Record<string, string>;
  effective: Record<string, string>;
  api_formats: LLMApiFormatOption[];
}

// 一份通用 LLM 连接配置（Base URL + 格式 + Key），可用于未保存时的探测/测试
export interface LLMConnection {
  llm_api_url: string;
  llm_api_key: string;
  llm_api_format: string;
}

export interface LLMTestResult {
  success: boolean;
  message: string;
  model?: string;
  api_format?: string;
  // 后端按 Base URL + API 格式解析出的真实请求地址（用于核对拼接结果）
  endpoint?: string;
  latency_ms?: number;
  reply?: string;
}

export async function getLLMConfigs(): Promise<LLMConfigs> {
  const { data } = await api.get('/sys_configs/llm');
  return data;
}

export async function saveLLMConfigs(configs: Record<string, string>): Promise<{ success: boolean; saved_keys?: string[] }> {
  const { data } = await api.put('/sys_configs/llm', { configs });
  return data;
}

// 后端按 Base URL + API 格式探测 <base>/models（失败不抛 500，用 success=false 表达）
export async function listLLMModels(conn: LLMConnection): Promise<{ success: boolean; models?: string[]; message?: string }> {
  const { data } = await api.post('/sys_configs/llm/models', conn);
  return data;
}

// 用一次最小对话验证连通性（后端直调）
export async function testLLMConnection(conn: LLMConnection, model: string): Promise<LLMTestResult> {
  const { data } = await api.post('/sys_configs/llm/test', { ...conn, model });
  return data;
}

export interface DatabaseConfig {
  oracle_host: string;
  oracle_port: string;
  oracle_service: string;
  oracle_user: string;
  oracle_password: string;
}

export async function getDatabaseConfig(): Promise<{ configs: DatabaseConfig }> {
  const { data } = await api.get('/sys_configs/database');
  return data;
}

export async function saveDatabaseConfig(configs: Record<string, string>): Promise<{ success: boolean; saved_keys: string[] }> {
  const { data } = await api.put('/sys_configs/database', { configs });
  return data;
}

export async function testDatabaseConnection(configs: Record<string, string>): Promise<{ success: boolean; message: string }> {
  const { data } = await api.post('/sys_configs/database/test', { configs });
  return data;
}

// 界面偏好：AI 助手悬浮球显隐（默认关闭，系统设置页开启后才出现）
export interface UiConfigs {
  ai_assistant_enabled: boolean;
}

export async function getUiConfigs(): Promise<UiConfigs> {
  const { data } = await api.get('/sys_configs/ui');
  return data;
}

export async function saveUiConfigs(enabled: boolean): Promise<{ success: boolean; ai_assistant_enabled: boolean }> {
  const { data } = await api.put('/sys_configs/ui', { enabled });
  return data;
}

/** 偏好变更后广播，让已挂载的悬浮球即时响应（无需刷新页面）。 */
export const UI_CONFIG_CHANGED_EVENT = 'zoe-ui-config-changed';

