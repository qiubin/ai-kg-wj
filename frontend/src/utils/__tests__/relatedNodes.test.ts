import { describe, expect, it } from 'vitest';
import type { NodeTableRow } from '../../pages/knowledge/graph/nodeTableColumns';
import {
  buildRelatedNodeEntries,
  extractMentionEvidence,
  extractRelationEvidence,
  toRelatedReviewableNodes,
} from '../../pages/knowledge/graph/relatedNodes';

function makeNode(overrides: Partial<NodeTableRow> & Pick<NodeTableRow, 'id' | 'name' | 'label'>): NodeTableRow {
  return {
    status: 'active',
    quality_score: 0.85,
    ...overrides,
  };
}

describe('buildRelatedNodeEntries', () => {
  it('groups multiple relations to the same node, includes pending nodes, and prioritizes issues first', () => {
    const disease = makeNode({ id: 'd1', name: '急性心肌梗死', label: 'Disease', dict_term_code: 'I21.900' });
    const symptomOk = makeNode({
      id: 's1',
      name: '胸痛',
      label: 'Symptom',
      dict_term_code: 'SYM001',
      properties: { description: '胸骨后压榨性疼痛' },
    });
    const examPending = makeNode({
      id: 'e1',
      name: 'ST段抬高',
      label: 'ExamBasis',
      status: 'pending',
      quality_flags: ['basis_no_dict_code'],
      properties: { code: 'RAW01' },
    });
    const labRelIssue = makeNode({
      id: 'l1',
      name: '肌钙蛋白I',
      label: 'LabItem',
      dict_term_code: 'LAB001',
    });

    const rels = [
      {
        id: 'r1',
        direction: 'outbound',
        start_node_id: 'd1',
        end_node_id: 's1',
        relation_type: 'HAS_SYMPTOM',
        relation_name: '临床症状',
        status: 'active',
      },
      {
        id: 'r2',
        direction: 'inbound',
        start_node_id: 's1',
        end_node_id: 'd1',
        relation_type: 'INDICATES',
        relation_name: '提示疾病',
        status: 'active',
      },
      {
        id: 'r3',
        direction: 'outbound',
        start_node_id: 'd1',
        end_node_id: 'e1',
        relation_type: 'DISEASE_HAS_EXAM_BASIS',
        relation_name: '检查依据',
        status: 'pending',
        quality_flags: ['basis_endpoint_no_code'],
      },
      {
        id: 'r4',
        direction: 'outbound',
        start_node_id: 'd1',
        end_node_id: 'l1',
        relation_type: 'DISEASE_HAS_LAB_BASIS',
        relation_name: '检验依据',
        status: 'pending',
      },
      // Self-loop & missing target should be ignored cleanly
      {
        id: 'r-self',
        direction: 'outbound',
        start_node_id: 'd1',
        end_node_id: 'd1',
        relation_type: 'SELF',
        relation_name: '自环',
      },
      {
        id: 'r-missing',
        direction: 'outbound',
        start_node_id: 'd1',
        end_node_id: 'missing-id',
        relation_type: 'GHOST',
        relation_name: '缺失',
      },
    ];

    const entries = buildRelatedNodeEntries('d1', rels, [disease, symptomOk, examPending, labRelIssue]);

    expect(entries.map((e) => e.node.id)).toEqual(['e1', 'l1', 's1']);

    const examEntry = entries[0];
    expect(examEntry.hasNodeIssue).toBe(true);
    expect(examEntry.nodeIssues.map((t) => t.label)).toEqual(['缺字典码']);
    expect(examEntry.code).toBe('RAW01');
    expect(examEntry.codeFromDict).toBe(false);

    const labEntry = entries[1];
    expect(labEntry.hasNodeIssue).toBe(false);
    expect(labEntry.relIssueCount).toBe(1);
    expect(labEntry.hasAnyIssue).toBe(true);
    expect(labEntry.code).toBe('LAB001');
    expect(labEntry.codeFromDict).toBe(true);

    const symptomEntry = entries[2];
    expect(symptomEntry.relations).toHaveLength(2);
    expect(symptomEntry.filledPropCount).toBe(1);
    expect(symptomEntry.hasAnyIssue).toBe(false);

    const reviewables = toRelatedReviewableNodes(
      entries,
      {},
      { ExamBasis: '检查所见', LabItem: '检验项目', Symptom: '症状' },
    );
    expect(reviewables[0]).toMatchObject({
      id: 'e1',
      labelName: '检查所见',
      code: 'RAW01',
      relationSummary: '检查依据',
      hasIssue: true,
      issueLabels: ['缺字典码'],
    });
    expect(reviewables[2].relationSummary).toBe('临床症状 / 提示疾病');
  });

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
