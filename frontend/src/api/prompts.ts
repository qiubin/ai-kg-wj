import { api } from './client';

export interface PromptConfigs {
  [key: string]: {
    value: string;
    description: string;
  };
}

export async function getPromptConfigs() {
  const { data } = await api.get('/prompts');
  return data as PromptConfigs;
}

export async function savePromptConfigs(configs: Record<string, string>) {
  const { data } = await api.put('/prompts', { configs });
  return data;
}
