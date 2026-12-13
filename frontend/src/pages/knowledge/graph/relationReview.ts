import type { KgNodeRelationshipsPage, updateKgRelationship } from '../../../api/knowledge';

export const SUPPORT_LABELS = {
  SUPPORTED: '证据支持', PARTIALLY_SUPPORTED: '部分支持', INSUFFICIENT: '证据不足',
  UNVERIFIED: '未验证', CONFLICTED: '存在冲突', LEGACY: '历史数据',
};

export type SourceDetails = {
  doc_id?: string;
  doc_title?: string;
  chunk_index?: number;
  page_no?: number;
  scope_heading?: string;
  source_row?: string;
  source_prefix?: string;
  source_suffix?: string;
  verification?: { model: string; verdict: string; reason: string };
};
type Claim = {
  quote?: string;
  properties?: Record<string, unknown>;
  span?: SourceDetails;
  flags?: string[];
  support_status?: keyof typeof SUPPORT_LABELS;
};

export function readClaims(raw?: string | null): { claims: Claim[]; source?: SourceDetails } {
  try {
    const data = JSON.parse(raw || '{}');
    const alternatives = data?.unreviewed_claims ?? data?.other_statements;
    // Preserve backend indices. Filtering out a malformed slot could confirm the wrong claim.
    const claims = Array.isArray(alternatives)
      ? alternatives.map(c => c && typeof c === 'object' ? c : {}) : [];
    return { claims, source: data };
  } catch {
    return { claims: [] };
  }
}

export function reviewScopes(data?: Partial<KgNodeRelationshipsPage> | null) {
  return [
    { value: 'all', label: '全部 (' + (data?.total_all ?? 0) + ')' },
    { value: 'usable', label: '证据可用 (' + (data?.usable_total ?? 0) + ')' },
    { value: 'unsupported', label: '证据待核 (' + (data?.unsupported_total ?? 0) + ')' },
    { value: 'evidence', label: '按引文' },
    { value: 'literal', label: data?.literal_total == null ? '直引初筛' : '直引初筛 (' + data.literal_total + ')' },
    { value: 'issues', label: '待核对 (' + (data?.issue_total ?? 0) + ')' },
  ];
}

export async function confirmStatement(
  row: { id: string; review_token?: string },
  index: number,
  update: typeof updateKgRelationship,
  refresh: () => Promise<void> | void,
) {
  if (!row.review_token) throw new Error('缺少审核凭据，请刷新并重新核对');
  await update(row.id, { status: 'active', confirm_claim: index, review_token: row.review_token });
  await refresh();
}
