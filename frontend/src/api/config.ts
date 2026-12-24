import { api } from './client';

export async function getConfig() {
  const { data } = await api.get('/config');
  return data;
}
