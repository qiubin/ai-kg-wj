import { useMemo } from 'react';
import type { KnowledgeTemplate } from '../../../api/knowledge';
import { readRelationProperties } from '../../../utils/graphRelationProperties';
import { DEFAULT_LABEL_MAP, type GraphRelationDefinition } from './constants';

// 图谱模板派生数据：关系定义、类别翻译、节点类型选项。
export function useGraphMeta(templates: KnowledgeTemplate[], allNodes: any[]) {
  const relationDefinitions = useMemo<GraphRelationDefinition[]>(() => {
    const orderedTemplates = [...templates].sort((a, b) =>
      Number(b.id.startsWith('tpl_biz_')) - Number(a.id.startsWith('tpl_biz_')) || a.id.localeCompare(b.id));
    return orderedTemplates.flatMap(({ payload }) => {
      const relations = payload.relation_templates || payload.relationTemplates;
      return (Array.isArray(relations) ? relations : []).map(relation => ({
        code: relation.relationCode || relation.relation_code || relation.code || '',
        name: relation.relationName || relation.relation_name || relation.name || '',
        source: relation.sourceClassCode || relation.source_class_code || '',
        target: relation.targetClassCode || relation.target_class_code || '',
        properties: readRelationProperties(relation.rel_properties),
      }));
    });
  }, [templates]);

  const relationOptionsFor = (source: string, target: string) => {
    const matches = relationDefinitions.filter(relation =>
      relation.code && (!relation.source || relation.source === source) && (!relation.target || relation.target === target));
    const specificity = (relation: GraphRelationDefinition) => 2 * Number(Boolean(relation.source)) + Number(Boolean(relation.target));
    matches.sort((a, b) => specificity(b) - specificity(a));
    return matches.filter((relation, index) => matches.findIndex(match => match.code === relation.code) === index);
  };

  // Translation map for category labels (template classes + default dictionary)
  const labelToNameMap = useMemo(() => {
    const map: Record<string, string> = { ...DEFAULT_LABEL_MAP };
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const code = nc.classCode || nc.class_code || nc.code || nc.label;
          const name = nc.className || nc.class_name || nc.name;
          if (code && name) {
            map[code] = name;
          }
        });
      }
    });
    return map;
  }, [templates]);

  // Node type options extracted from graph templates + actual data labels
  const nodeTypeOptions = useMemo(() => {
    const typeMap = new Map<string, string>();
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const code = nc.classCode || nc.class_code || nc.code || nc.label;
          const name = nc.className || nc.class_name || nc.name;
          if (code) {
            typeMap.set(code, name || labelToNameMap[code] || code);
          }
        });
      }
    });
    // Add existing labels from dataset
    allNodes.forEach(n => {
      if (n.label && !typeMap.has(n.label)) {
        typeMap.set(n.label, labelToNameMap[n.label] || n.label);
      }
    });
    return Array.from(typeMap.entries()).map(([val, lbl]) => ({
      value: val,
      label: lbl,
    }));
  }, [templates, allNodes, labelToNameMap]);

  return { relationDefinitions, relationOptionsFor, labelToNameMap, nodeTypeOptions };
}
