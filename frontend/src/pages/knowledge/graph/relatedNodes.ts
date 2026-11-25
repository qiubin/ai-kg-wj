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
