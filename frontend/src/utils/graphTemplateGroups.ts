import type { GraphTemplateGroup, KnowledgeTemplate } from '../api/knowledge';

// Fallback before the API responds; mirrors the backend seed packs
// (graph_template_group_service). The authoritative config always comes
// from GET /knowledge/template-groups.
export const GRAPH_TEMPLATE_GROUPS: GraphTemplateGroup[] = [
  {
    id: 'disease', name: '疾病',
    enabled_rule_categories: ['suspected', 'differential'],
    categories: ['disease', 'drug', 'symptom', 'lab', 'lab_subitem', 'exam', 'exam_basis', 'treatment', 'procedure'],
    dict_sources: ['ICD10_DICT', 'KNOWLEDGE_DRUG', 'KNOWLEDGE_SYMPTOM', 'KNOWLEDGE_LAB_ITEM', 'KNOWLEDGE_LAB_SUBITEM', 'KNOWLEDGE_EXAM', 'KNOWLEDGE_TREATMENT', 'KNOWLEDGE_OPERATION'],
    default_template_id: '', description: '疾病域整包：图谱模板 + 全套西医字典',
  },
  {
    id: 'tcm', name: '中医',
    enabled_rule_categories: [],
    categories: ['tcm'], dict_sources: ['TCM_KNOWLEDGE'],
    default_template_id: '', description: '中医整包：字典源为业务库 K_KNOWLEDGE TYPE=24（方剂/中成药）',
  },
  {
    id: 'shared', name: '公共',
    enabled_rule_categories: [],
    categories: [], dict_sources: [],
    default_template_id: '', description: '纯编辑分组，不参与抽取',
  },
];

export function defaultTemplateGroup(key: string, groups: GraphTemplateGroup[] = GRAPH_TEMPLATE_GROUPS): string {
  // Earlier versions saved detailed subgroup paths; fold them into the category.
  const category = key.split('/')[0];
  return groups.some(group => group.id === category) ? category : 'disease';
}

export function graphTemplateGroup(template: KnowledgeTemplate, groups: GraphTemplateGroup[] = GRAPH_TEMPLATE_GROUPS): string {
  const saved = template.payload.management_group;
  if (typeof saved === 'string' && groups.some(group => group.id === saved.split('/')[0])) {
    return defaultTemplateGroup(saved, groups);
  }
  const classes = template.payload.node_classes ?? template.payload.nodeClasses;
  const root = Array.isArray(classes) ? classes[0] : undefined;
  const code = String(root?.classCode ?? root?.class_code ?? root?.code ?? template.payload.node_label ?? '');
  if (['Alias', 'CLINICAL_GUIDELINES', 'PopulationStratum', 'FILL_INDICATORS'].includes(code)) return 'shared';
  if (code === 'TcmPrescription') return 'tcm';
  return 'disease';
}
