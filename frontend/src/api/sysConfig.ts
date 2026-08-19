import { api } from './client';

export async function getLLMConfigs(): Promise<{ configs: Record<string, string>, effective: Record<string, string> }> {
  const { data } = await api.get('/sys_configs/llm');
  return data;
}

export async function saveLLMConfigs(configs: Record<string, string>): Promise<{ success: boolean }> {
  const { data } = await api.put('/sys_configs/llm', { configs });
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
