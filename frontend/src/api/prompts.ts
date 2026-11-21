import { api } from './client';

export interface PromptConfigEntry {
  value: string;
  description: string;
}

export interface PromptConfigs {
  /** 页面保存过的全局覆盖值（未保存过则为空对象） */
  configs: Record<string, PromptConfigEntry>;
  /** 代码内置的默认提示词，用于预填输入框与「恢复默认」 */
  defaults: Record<string, string>;
}

export async function getPromptConfigs() {
  const { data } = await api.get('/prompts');
  return data as PromptConfigs;
}

export async function savePromptConfigs(configs: Record<string, string>) {
  const { data } = await api.put('/prompts', { configs });
  return data as { success: boolean; saved_keys: string[] };
}
/** 删除单个 key 的 DB 覆盖行（恢复为代码内置默认值） */
export async function deletePromptConfig(key: string) {
  const { data } = await api.delete(`/prompts/${encodeURIComponent(key)}`);
  return data as { success: boolean; key: string; removed: boolean };
}
