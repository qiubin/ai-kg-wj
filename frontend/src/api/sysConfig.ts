import { api } from './client';

export async function getLLMConfigs(): Promise<{ configs: Record<string, string>, effective: Record<string, string> }> {
  const { data } = await api.get('/sys_configs/llm');
  return data;
}

export async function saveLLMConfigs(configs: Record<string, string>): Promise<{ success: boolean }> {
  const { data } = await api.put('/sys_configs/llm', { configs });
  return data;
}
