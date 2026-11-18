import type { GraphTemplateGroup, KnowledgeTemplate } from '../api/knowledge';

// Management groups organize the editor; they do not change graph class parents or relations.
export const GRAPH_TEMPLATE_GROUPS = [
  { id: 'disease', name: '疾病' },
  { id: 'tcm', name: '中医' },
  { id: 'shared', name: '公共' },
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
