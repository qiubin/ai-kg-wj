import { api } from './client';

export interface LocalSynonymItem {
  id: string;
  category: string;
  category_label: string;
  target_code: string;
  target_term: string;
  /** 目标标准词在同一字典里另有的编码（同一概念挂两套编码） */
  alt_codes: LocalSynonymAltCode[];
  synonym: string;
  norm_synonym: string;
  source: 'manual' | 'ai' | string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface LocalSynonymListPayload {
  total: number;
  items: LocalSynonymItem[];
  stats: {
    total: number;
    enabled: number;
    manual: number;
    ai: number;
    by_category: Record<string, number>;
  };
  category_labels: Record<string, string>;
  disease_options?: string[];
}

/** 同一概念在字典里挂着的另一套编码（标准名相同、编码不同） */
export interface LocalSynonymAltCode {
  code: string;
  term: string;
}

export interface LocalSynonymConflict {
  synonym: string;
  existing_code: string;
  existing_term: string;
}

/** AI 建议的新词：采纳后转为字典补充审核的候选，没进镜像 */
export interface LocalSynonymDeferredTerm {
  term: string;
  /** 本次因此跳过、发布后再补的同义词 */
  synonyms: string[];
}

export interface LocalSynonymCreateResult {
  added: number;
  skipped: string[];
  conflicts: LocalSynonymConflict[];
  items?: LocalSynonymItem[];
  alt_codes?: LocalSynonymAltCode[];
  deferred_synonyms?: LocalSynonymDeferredTerm[];
  /** 没写进去的条目及原因 */
  errors?: { synonym: string; reason: string }[];
}

export interface LocalSynonymAiSuggestion {
  category: string;
  category_label: string;
  target_code: string;
  target_term: string;
  synonym: string;
  is_new_term?: boolean;
}

export interface LocalSynonymAiSuggestResult {
  mode?: 'disease' | 'pending' | 'category' | string;
  disease_name?: string;
  category?: string;
  category_label?: string;
  scanned_terms: number;
  lab_matched_terms?: number;
  exam_matched_terms?: number;
  new_exam_terms?: number;
  unmatched_lab?: string[];
  suggestions: LocalSynonymAiSuggestion[];
}

export interface DictTermOption {
  id: string;
  code: string;
  term: string;
  category: string;
}

export async function listLocalSynonyms(params: {
  category?: string;
  source?: string;
  enabled?: boolean;
  q?: string;
  limit?: number;
  offset?: number;
}): Promise<LocalSynonymListPayload> {
  const { data } = await api.get('/dict/synonyms', { params });
  return data;
}

export async function createLocalSynonyms(payload: {
  category: string;
  target_code: string;
  target_term: string;
  synonyms: string | string[];
  source?: 'manual' | 'ai';
  enabled?: boolean;
}): Promise<LocalSynonymCreateResult> {
  const { data } = await api.post('/dict/synonyms', payload);
  return data;
}

export async function batchCreateLocalSynonyms(
  items: {
    category: string;
    target_code: string;
    target_term: string;
    synonym: string;
    source?: string;
    is_new_term?: boolean;
  }[],
): Promise<LocalSynonymCreateResult> {
  const { data } = await api.post('/dict/synonyms/batch', { items });
  return data;
}

export async function updateLocalSynonym(
  synId: string,
  payload: { synonym?: string; enabled?: boolean },
): Promise<LocalSynonymItem> {
  const { data } = await api.put(`/dict/synonyms/${encodeURIComponent(synId)}`, payload);
  return data;
}

export async function deleteLocalSynonym(synId: string): Promise<{ deleted: string }> {
  const { data } = await api.delete(`/dict/synonyms/${encodeURIComponent(synId)}`);
  return data;
}

export async function aiSuggestLocalSynonyms(payload: {
  mode: 'disease' | 'pending' | 'category';
  disease_name?: string;
  include_lab?: boolean;
  include_exam?: boolean;
  category?: string;
  query?: string;
  term_codes?: string[];
  limit?: number;
}): Promise<LocalSynonymAiSuggestResult> {
  const { data } = await api.post('/dict/synonyms/ai-suggest', payload);
  return data;
}

export async function searchDictTermsForSynonym(category: string, q?: string, limit = 30): Promise<DictTermOption[]> {
  const { data } = await api.get<{ total: number; items: DictTermOption[] }>('/dict/terms', {
    params: { category, q: q?.trim() || undefined, limit, offset: 0 },
  });
  return data.items || [];
}
