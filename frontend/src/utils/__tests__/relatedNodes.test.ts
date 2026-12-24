import { describe, expect, it } from 'vitest';
import type { NodeTableRow } from '../../pages/knowledge/graph/nodeTableColumns';
import {
  extractMentionEvidence,
  extractRelationEvidence,
} from '../../pages/knowledge/graph/relatedNodes';

function makeNode(overrides: Partial<NodeTableRow> & Pick<NodeTableRow, 'id' | 'name' | 'label'>): NodeTableRow {
  return {
    status: 'active',
    quality_score: 0.85,
    ...overrides,
  };
}

describe('related node evidence', () => {
  it('extracts mention and relation evidence safely', () => {
    const node = makeNode({
      id: 'n1',
      name: '胸痛',
      label: 'Symptom',
      doc_id: 'doc-1',
      evidence_json: JSON.stringify({
        mention: { quote: '典型表现为持续胸痛', page_no: 3, section: '临床表现', chunk_index: 5 },
      }),
    });

    expect(extractMentionEvidence(node)).toEqual({
      docId: 'doc-1',
      quote: '典型表现为持续胸痛',
      page: 3,
      section: '临床表现',
      chunkIndex: 5,
    });

    expect(
      extractRelationEvidence({
        id: 'r1',
        direction: 'outbound',
        relation_type: 'HAS_SYMPTOM',
        relation_name: '症状',
        doc_id: 'doc-2',
        evidence_json: JSON.stringify({ quote: '表现为胸骨后疼痛', page_no: 4 }),
      }),
    ).toEqual({
      docId: 'doc-2',
      quote: '表现为胸骨后疼痛',
      page: 4,
      section: undefined,
      chunkIndex: undefined,
    });
  });
});
