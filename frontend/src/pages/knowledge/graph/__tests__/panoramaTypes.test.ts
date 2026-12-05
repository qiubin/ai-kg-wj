import { describe, expect, it } from 'vitest';
import type { DiseaseSubgraphResponse } from '../../../../api/knowledge';
import { computeNeo4jLayout, type LayoutNodeInput } from '../neo4jLayout';
import {
  buildSubgraphIndex,
  countExpandableChildren,
  findPathFromRoots,
  formatJudgmentSummary,
} from '../panoramaTypes';
import { buildPanoramaTreeRows } from '../PanoramaTreeView';

function makeSampleSubgraph(): DiseaseSubgraphResponse {
  return {
    root_ids: ['d1'],
    root_nodes: [],
    sibling_diseases: [],
    nodes: [
      {
        id: 'd1',
        name: '急性ST段抬高型心肌梗死',
        label: 'Disease',
        code: 'I21.3',
        code_from_dict: true,
        status: 'active',
        is_synced: false,
        score: 95,
        properties: {},
        conflicts: {},
        source_doc_ids: ['doc1'],
        has_hard_issue: false,
        hard_issue_flags: [],
        soft_hint_flags: [],
        conflict_count: 0,
        depth: 0,
        dimension: 'root',
        out_degree: 2,
        total_neighbor_count: 2,
        external_neighbor_count: 0,
      },
      {
        id: 'plan1',
        name: '药物治疗',
        label: 'TREATMENT_PALN',
        code: '',
        code_from_dict: false,
        status: 'active',
        is_synced: false,
        score: 80,
        properties: {},
        conflicts: {},
        source_doc_ids: ['doc1'],
        has_hard_issue: false,
        hard_issue_flags: [],
        soft_hint_flags: [],
        conflict_count: 0,
        depth: 1,
        dimension: 'plan',
        out_degree: 1,
        total_neighbor_count: 2,
        external_neighbor_count: 0,
      },
      {
        id: 'drug1',
        name: '硫酸氢氯吡格雷',
        label: 'Drug',
        code: 'D001',
        code_from_dict: true,
        status: 'active',
        is_synced: false,
        score: 90,
        properties: {},
        conflicts: {},
        source_doc_ids: ['doc1'],
        has_hard_issue: false,
        hard_issue_flags: [],
        soft_hint_flags: [],
        conflict_count: 0,
        depth: 2,
        dimension: 'drug',
        out_degree: 1,
        total_neighbor_count: 2,
        external_neighbor_count: 0,
      },
      {
        id: 'reg1',
        name: '负荷剂量300mg',
        label: 'DosageRegimen',
        code: '',
        code_from_dict: false,
        status: 'active',
        is_synced: false,
        score: 70,
        properties: {},
        conflicts: {},
        source_doc_ids: ['doc1'],
        has_hard_issue: false,
        hard_issue_flags: [],
        soft_hint_flags: [],
        conflict_count: 0,
        depth: 3,
        dimension: 'drug',
        out_degree: 0,
        total_neighbor_count: 1,
        external_neighbor_count: 0,
      },
      {
        id: 'eb1',
        name: 'ST段弓背抬高',
        label: 'ExamBasis',
        code: '',
        code_from_dict: false,
        status: 'pending',
        is_synced: false,
        score: 60,
        properties: {},
        conflicts: {},
        source_doc_ids: ['doc1'],
        has_hard_issue: true,
        hard_issue_flags: ['basis_no_dict_code'],
        soft_hint_flags: [],
        conflict_count: 0,
        depth: 1,
        dimension: 'basis',
        out_degree: 0,
        total_neighbor_count: 1,
        external_neighbor_count: 0,
      },
    ],
    edges: [
      {
        id: 'e1',
        source: 'd1',
        target: 'plan1',
        start_node_id: 'd1',
        end_node_id: 'plan1',
        relation_type: 'DISEASE_HAS_TREATMENT_PALN',
        relation_name: '治疗方案',
        relation_display_name: '治疗方案',
        properties: {},
        status: 'active',
        is_synced: false,
        quality_flags: [],
        has_issue: false,
        issue_flags: [],
        depth: 1,
      },
      {
        id: 'e2',
        source: 'plan1',
        target: 'drug1',
        start_node_id: 'plan1',
        end_node_id: 'drug1',
        relation_type: 'TREATMENT_PALN_HAS_DRUG',
        relation_name: '方案用药',
        relation_display_name: '方案用药',
        properties: {},
        status: 'active',
        is_synced: false,
        quality_flags: [],
        has_issue: false,
        issue_flags: [],
        depth: 2,
      },
      {
        id: 'e3',
        source: 'drug1',
        target: 'reg1',
        start_node_id: 'drug1',
        end_node_id: 'reg1',
        relation_type: 'DRUG_HAS_DOSAGE_REGIMEN',
        relation_name: '用药方案',
        relation_display_name: '用药方案',
        properties: {},
        status: 'active',
        is_synced: false,
        quality_flags: [],
        has_issue: false,
        issue_flags: [],
        depth: 3,
      },
      {
        id: 'e4',
        source: 'd1',
        target: 'eb1',
        start_node_id: 'd1',
        end_node_id: 'eb1',
        relation_type: 'DISEASE_HAS_EXAM_BASIS',
        relation_name: '检查依据',
        relation_display_name: '检查依据',
        properties: { polarity: 'POS', role: 'DIAGNOSTIC' },
        status: 'pending',
        is_synced: false,
        quality_flags: ['basis_endpoint_no_code'],
        has_issue: true,
        issue_flags: ['basis_endpoint_no_code'],
        depth: 1,
      },
    ],
    standards: [
      {
        id: 'std1',
        edge_id: 'e4',
        disease_code: 'I21.3',
        item_kind: 'exam',
        item_name: 'ST段弓背抬高',
        judgment: { kind: 'polarity', polarity: 'POS' },
        status: 'pending',
      },
    ],
    rules: [
      {
        id: 'rule1',
        disease_code: 'I21.3',
        rule_type: 'k_of_n',
        condition: {},
        source_edge_ids: ['e4'],
        evidence_texts: ['ST段弓背抬高提示STEMI'],
        llm_reason: '典型心电图改变',
        status: 'pending',
      },
    ],
    summary: {
      total_nodes: 5,
      total_edges: 4,
      hop1_nodes: 2,
      hop2plus_nodes: 2,
      hop1_edges: 2,
      hop2plus_edges: 2,
      pending_nodes: 1,
      pending_edges: 1,
      standards_count: 1,
      standards_pending: 1,
      rules_count: 1,
      rules_pending: 1,
      total_pending: 4,
      coded_nodes: 2,
      codable_nodes: 3,
      coded_rate: 0.6667,
    },
  };
}

describe('panoramaTypes & PanoramaTreeView helpers', () => {
  it('builds subgraph index with dimension buckets, pending queue, and 3-hop path resolution', () => {
    const idx = buildSubgraphIndex(makeSampleSubgraph());
    expect(idx.dimensionBuckets.map((b) => b.key)).toEqual(['plan', 'basis']);
    expect(idx.pendingQueue.map((q) => q.key)).toEqual([
      'node:eb1',
      'edge:e4',
      'standard:std1',
      'rule:rule1',
    ]);
    expect(findPathFromRoots(idx, 'reg1')).toEqual(['d1', 'plan1', 'drug1', 'reg1']);
    expect(countExpandableChildren(idx, 'plan1')).toBe(1);
    expect(countExpandableChildren(idx, 'eb1')).toBe(2); // 1 standard + 1 rule
  });

  it('builds nested tree rows and filters properly by onlyPending and keyword', () => {
    const idx = buildSubgraphIndex(makeSampleSubgraph());
    const full = buildPanoramaTreeRows(idx, false, '');
    expect(full).toHaveLength(2);
    const planGroup = full.find((r) => r.entityId === 'plan');
    expect(planGroup?.children?.[0].name).toBe('药物治疗');
    expect(planGroup?.children?.[0].children?.[0].name).toBe('硫酸氢氯吡格雷');
    expect(planGroup?.children?.[0].children?.[0].children?.[0].name).toBe('负荷剂量300mg');

    const pendingOnly = buildPanoramaTreeRows(idx, true, '');
    expect(pendingOnly.map((r) => r.entityId)).toEqual(['basis']);
    expect(pendingOnly[0].children?.[0].children?.map((c) => c.rowKind)).toEqual(['standard', 'rule']);

    const kwSearch = buildPanoramaTreeRows(idx, false, '负荷剂量');
    expect(kwSearch.map((r) => r.entityId)).toEqual(['plan']);
  });

  it('formats judgment summary cleanly', () => {
    expect(formatJudgmentSummary({ kind: 'percentile', operator: '>', percentile: 99 })).toContain('99 百分位');
    expect(formatJudgmentSummary({ kind: 'polarity', polarity: 'POS' })).toContain('阳性');
  });

  it('lays out 180+ real nodes and expanded multi-hop children with zero circle overlap', () => {
    const groups = ['plan', 'basis', 'drug', 'treatment_op', 'exam_image', 'symptom', 'complication'];
    const nodes: LayoutNodeInput[] = [
      { id: 'root', radius: 48, depth: 0, group: 'root', isRoot: true, childCount: 0, hasIssue: false },
    ];
    for (let i = 0; i < 160; i += 1) {
      nodes.push({
        id: `n${i}`,
        radius: i < 5 ? 36 : 32,
        depth: 1,
        group: groups[i % groups.length],
        isRoot: false,
        childCount: i < 5 ? 8 : 0,
        hasIssue: i % 11 === 0,
        parentId: 'root',
      });
    }
    // Expand 20 2-hop children from hubs n0 and n1
    for (let c = 0; c < 20; c += 1) {
      nodes.push({
        id: `child${c}`,
        radius: 29,
        depth: 2,
        group: 'drug',
        isRoot: false,
        childCount: 0,
        hasIssue: false,
        parentId: c < 10 ? 'n0' : 'n1',
      });
    }
    const pos = computeNeo4jLayout(nodes, []);
    expect(pos.size).toBe(nodes.length);

    let overlapPairs = 0;
    for (let i = 0; i < nodes.length; i += 1) {
      const pi = pos.get(nodes[i].id)!;
      for (let j = i + 1; j < nodes.length; j += 1) {
        const pj = pos.get(nodes[j].id)!;
        const dist = Math.hypot(pj.x - pi.x, pj.y - pi.y);
        // Must strictly avoid touching circles (even tighter check than NODE_GAP)
        if (dist < nodes[i].radius + nodes[j].radius + 10) {
          overlapPairs += 1;
        }
      }
    }
    expect(overlapPairs).toBe(0);
  });
});
