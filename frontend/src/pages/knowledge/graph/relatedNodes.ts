import type { DocumentItem } from '../../../types';
import {
  DEFAULT_LABEL_MAP,
  extractIssueTags,
  storedScore,
  type IssueTagInfo,
} from './constants';
import type { NodeTableRow } from './nodeTableColumns';

export interface RelatedNodeLink {
  id: string;
  direction: 'outbound' | 'inbound';
  relation_type: string;
  relation_name: string;
  status?: string;
  quality_flags?: unknown;
  doc_id?: string | null;
  doc_title?: string | null;
  evidence_json?: string | null;
  properties?: Record<string, unknown>;
}

export interface RelatedNodeEntry {
  node: NodeTableRow;
  relations: RelatedNodeLink[];
  nodeIssues: IssueTagInfo[];
  hasNodeIssue: boolean;
  relIssueCount: number;
  conflictCount: number;
  hasAnyIssue: boolean;
  code: string;
  codeFromDict: boolean;
  filledPropCount: number;
  score: number;
}

export interface RelatedReviewableNode {
  id: string;
  name?: string;
  doc_id?: string | null;
  documentName?: string;
  label?: string;
  labelName?: string;
  code?: string;
  relationSummary?: string;
  hasIssue?: boolean;
  issueLabels?: string[];
}

export interface RelatedNodeEvidenceQuote {
  docId: string;
  chunkIndex?: number;
  quote: string;
  page?: number;
  section?: string;
}

function readCode(node: NodeTableRow): { code: string; fromDict: boolean } {
  const dictCode = typeof node.dict_term_code === 'string' ? node.dict_term_code.trim() : '';
  if (dictCode) return { code: dictCode, fromDict: true };
  const propCode = typeof node.properties?.code === 'string' ? node.properties.code.trim() : '';
  if (propCode) return { code: propCode, fromDict: false };
  const propIcd = typeof node.properties?.icd10 === 'string' ? node.properties.icd10.trim() : '';
  if (propIcd) return { code: propIcd, fromDict: false };
  return { code: '', fromDict: false };
}

export function extractMentionEvidence(node: NodeTableRow): RelatedNodeEvidenceQuote | null {
  try {
    const parsed: unknown = JSON.parse(node.evidence_json || '');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const mention = (parsed as {
      mention?: {
        doc_id?: unknown;
        quote?: unknown;
        page_no?: unknown;
        section?: unknown;
        section_title?: unknown;
        chunk_index?: unknown;
      };
    }).mention;
    const quote = typeof mention?.quote === 'string' ? mention.quote.trim() : '';
    if (!quote) return null;
    const docId =
      typeof mention?.doc_id === 'string' && mention.doc_id.trim()
        ? mention.doc_id.trim()
        : (node.doc_id || '');
    if (!docId) return null;
    return {
      docId,
      chunkIndex: typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
      quote,
      page: typeof mention?.page_no === 'number' ? mention.page_no : undefined,
      section:
        typeof mention?.section_title === 'string'
          ? mention.section_title
          : typeof mention?.section === 'string'
            ? mention.section
            : undefined,
    };
  } catch {
    return null;
  }
}

export function extractRelationEvidence(rel: RelatedNodeLink): RelatedNodeEvidenceQuote | null {
  const docId = typeof rel.doc_id === 'string' ? rel.doc_id.trim() : '';
  try {
    const parsed: unknown = JSON.parse(rel.evidence_json || '');
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const doc = parsed as {
        doc_id?: unknown;
        quote?: unknown;
        page_no?: unknown;
        section_title?: unknown;
        section?: unknown;
        chunk_index?: unknown;
      };
      const quote = typeof doc.quote === 'string' ? doc.quote.trim() : '';
      const resolvedDocId = typeof doc.doc_id === 'string' && doc.doc_id.trim() ? doc.doc_id.trim() : docId;
      if (quote && resolvedDocId) {
        return {
          docId: resolvedDocId,
          chunkIndex: typeof doc.chunk_index === 'number' ? doc.chunk_index : undefined,
          quote,
          page: typeof doc.page_no === 'number' ? doc.page_no : undefined,
          section:
            typeof doc.section_title === 'string'
              ? doc.section_title
              : typeof doc.section === 'string'
                ? doc.section
                : undefined,
        };
      }
    } else if (Array.isArray(parsed) && typeof parsed[0] === 'string' && parsed[0].trim() && docId) {
      return { docId, quote: parsed[0].trim() };
    }
  } catch {
    return null;
  }
  return null;
}

/**
 * 从当前节点的关联关系中聚合并去重得到全部关联节点（包含 active 与 pending），
 * 供审核抽屉「关联节点」页签与 AI 审核弹窗复用。
 */
export function buildRelatedNodeEntries(
  selectedNodeId: string,
  currentRelations: any[],
  allNodes: NodeTableRow[],
): RelatedNodeEntry[] {
  if (!selectedNodeId || !currentRelations.length) return [];

  const nodeById = new Map<string, NodeTableRow>();
  for (const n of allNodes) {
    if (n?.id) nodeById.set(n.id, n);
  }

  const grouped = new Map<string, { node: NodeTableRow; relMap: Map<string, RelatedNodeLink> }>();

  for (const rel of currentRelations) {
    if (!rel) continue;
    const direction: 'outbound' | 'inbound' =
      rel.direction === 'outbound' || rel.direction === 'inbound'
        ? rel.direction
        : rel.start_node_id === selectedNodeId
          ? 'outbound'
          : 'inbound';
    const otherId: string | undefined = direction === 'outbound' ? rel.end_node_id : rel.start_node_id;
    if (!otherId || otherId === selectedNodeId) continue;

    const otherNode = nodeById.get(otherId);
    if (!otherNode) continue;

    let bucket = grouped.get(otherId);
    if (!bucket) {
      bucket = { node: otherNode, relMap: new Map() };
      grouped.set(otherId, bucket);
    }

    const relKey = String(
      rel.id || `${direction}:${rel.relation_type || ''}:${rel.relation_name || ''}`,
    );
    if (!bucket.relMap.has(relKey)) {
      bucket.relMap.set(relKey, {
        id: String(rel.id || relKey),
        direction,
        relation_type: String(rel.relation_type || ''),
        relation_name: String(rel.relation_name || rel.relation_type || ''),
        status: rel.status,
        quality_flags: rel.quality_flags,
        doc_id: rel.doc_id,
        doc_title: rel.doc_title,
        evidence_json: rel.evidence_json,
        properties: rel.properties,
      });
    }
  }

  const entries: RelatedNodeEntry[] = [];
  for (const { node, relMap } of grouped.values()) {
    const relations = [...relMap.values()];
    const nodeIssues = extractIssueTags(node.quality_flags);
    const hasNodeIssue = node.status === 'pending' || nodeIssues.length > 0;
    const relIssueCount = relations.filter(
      (r) => r.status === 'pending' || extractIssueTags(r.quality_flags).length > 0,
    ).length;
    const conflictCount = Object.keys(node.conflicts || {}).length;
    const { code, fromDict } = readCode(node);
    const filledPropCount = Object.values(node.properties || {}).filter((v) => String(v ?? '').trim()).length;

    entries.push({
      node,
      relations,
      nodeIssues,
      hasNodeIssue,
      relIssueCount,
      conflictCount,
      hasAnyIssue: hasNodeIssue || relIssueCount > 0 || conflictCount > 0,
      code,
      codeFromDict: fromDict,
      filledPropCount,
      score: storedScore(node),
    });
  }

  return entries.sort((a, b) => {
    const nodeIssueDiff = Number(b.hasNodeIssue) - Number(a.hasNodeIssue);
    if (nodeIssueDiff !== 0) return nodeIssueDiff;
    const anyIssueDiff = Number(b.hasAnyIssue) - Number(a.hasAnyIssue);
    if (anyIssueDiff !== 0) return anyIssueDiff;
    const labelDiff = String(a.node.label || '').localeCompare(String(b.node.label || ''));
    if (labelDiff !== 0) return labelDiff;
    return String(a.node.name || '').localeCompare(String(b.node.name || ''), 'zh-CN');
  });
}

export function toRelatedReviewableNodes(
  entries: RelatedNodeEntry[],
  docMap: Record<string, DocumentItem>,
  labelToNameMap: Record<string, string>,
): RelatedReviewableNode[] {
  return entries.map((entry) => {
    const relNames = [...new Set(entry.relations.map((r) => r.relation_name || r.relation_type).filter(Boolean))];
    const label = entry.node.label || '';
    const labelName = labelToNameMap[label] || DEFAULT_LABEL_MAP[label] || label;
    return {
      id: entry.node.id,
      name: entry.node.name,
      doc_id: entry.node.doc_id,
      documentName: entry.node.doc_id ? docMap[entry.node.doc_id]?.filename : undefined,
      label,
      labelName,
      code: entry.code || undefined,
      relationSummary: relNames.slice(0, 3).join(' / '),
      hasIssue: entry.hasNodeIssue || entry.conflictCount > 0,
      issueLabels: [
        ...entry.nodeIssues.map((tag) => tag.label),
        ...(entry.conflictCount > 0 ? [`差异 ${entry.conflictCount}`] : []),
      ],
    };
  });
}
