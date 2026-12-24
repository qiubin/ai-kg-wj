import { api } from '../../api/client';
import { message } from 'antd';
import { isAxiosError } from 'axios';

export interface Topic {
  id: string;
  name: string;
  layer: string;
  entity: string;
  terms: string[];
  question: string;
  fields: string[];
  extra?: string[];
  search: string;
  modified?: string;
}
export interface Paper {
  title: string;
  url: string;
  year: string;
  provider: string;
  doi: string;
  query?: string;
  topic?: string;
  id?: string;
}
export interface Passage {
  id: string;
  doc_id: string;
  title: string;
  page_no: number | null;
  section_title: string;
  quote: string;
  terms: string[];
}
export interface Statement {
  id: string;
  topic: string;
  claim: string;
  scenario: string;
  population: string;
  grade: string;
  entity: string;
  question: string;
  title: string;
  page: number;
  section: string;
  quote: string;
  attributes: Record<string, string>;
  verdict: string;
  accepted: boolean;
  blocked: boolean;
  stale: boolean;
  history: { reviewer: string; note: string; verdict: string; time: string }[];
}
export interface Condition {
  field: string;
  op: string;
  value: string;
  unit: string;
}
export interface Draft {
  id: string;
  statement: string;
  topic: string;
  category: string;
  population: string;
  scenario: string;
  action: string;
  mode: string;
  conditions: Condition[];
  trials?: { result: string; time: string }[];
  ready: boolean;
}
export interface Plan {
  version: string;
  mode: string;
  codes: string[];
  counts: Record<string, number>;
  blockers: string[];
  direct: Record<string, number>;
  excluded: string[];
  warnings: string[];
  items: { id: string; name: string; kind: string; origin: string; version: string }[];
}
export interface Batch extends Plan {
  id: string;
  status: string;
  created: string;
  events: { time: string; action: string; scenario: string; status: string; detail: string }[];
  receipts: Record<string, string>;
}
export interface Workspace {
  codes: string[];
  topics: Topic[];
  rules: [string, string, string][];
  layers: Record<string, string[]>;
  documents: { id: string; title: string; chunks: number }[];
  papers: Paper[];
  statements: Statement[];
  drafts: Draft[];
  batches: Omit<Batch, 'items' | 'receipts'>[];
}
export interface Context {
  ws: Workspace;
  topic: Topic;
  go: (page: string, topic?: string, category?: string) => void;
  refresh: () => Promise<void>;
}
export async function request<T>(path: string, body?: unknown, put = false): Promise<T> {
  const { data } = await api.request<T>({
    url: '/knowledge/hcm-lab' + path,
    method: put ? 'put' : body ? 'post' : 'get',
    data: body,
  });
  return data;
}
export function failure(e: unknown) {
  const detail = isAxiosError(e) ? e.response?.data?.detail : null;
  message.error(
    typeof detail === 'string'
      ? detail
      : Array.isArray(detail)
        ? '请检查必填项与输入长度'
        : '操作失败，请检查服务或联网状态',
  );
}
export function download(name: string, obj: unknown) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
  a.download = name + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
export const shortTime = (s: string) => new Date(s).toLocaleString('zh-CN', { hour12: false });
export function coverage(ws: Workspace, t: Topic) {
  const statements = ws.statements.filter((s) => s.topic === t.id && !s.stale);
  const sources = new Set(statements.map((s) => s.title.trim())).size;
  const accepted = statements.filter((s) => s.accepted).length;
  const conflict = statements.some((s) => s.blocked);
  const n = ws.drafts.filter((d) => d.ready && d.topic === t.id).length;
  return {
    sources,
    accepted,
    conflict,
    n,
    status: conflict ? '待裁决' : accepted ? '有采纳' : statements.length ? '待审核' : '待补证',
  };
}
