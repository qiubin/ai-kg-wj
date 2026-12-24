import { useMemo } from 'react';
import type { KnowledgeTemplate } from '../../../api/knowledge';
import { readRelationProperties } from '../../../utils/graphRelationProperties';
import { COMMON_PROP_LABELS, DEFAULT_LABEL_MAP, type GraphRelationDefinition } from './constants';

export function buildGraphNodeLabelMap(templates: KnowledgeTemplate[]): Record<string, string> {
  const map: Record<string, string> = Object.assign(Object.create(null), DEFAULT_LABEL_MAP);
  for (const { payload } of templates) {
    const classes = payload?.node_classes || payload?.nodeClasses;
    if (!Array.isArray(classes)) continue;
    for (const nodeClass of classes) {
      const code = nodeClass?.classCode || nodeClass?.class_code || nodeClass?.code || nodeClass?.label;
      const name = nodeClass?.className || nodeClass?.class_name || nodeClass?.name;
      if (typeof code === 'string' && typeof name === 'string' && code && name) map[code] = name;
    }
  }
  return map;
}

export function graphNodeDisplayName(code: string, templateLabels: Record<string, string>): string {
  const commonName = DEFAULT_LABEL_MAP[code];
  const templateName = templateLabels[code];
  if (typeof commonName === 'string' && commonName) return commonName;
  if (typeof templateName === 'string' && templateName) return templateName;
  return code || '未分类';
}

// 图谱模板派生数据：关系定义、类别翻译、节点类型选项。
export function useGraphMeta(templates: KnowledgeTemplate[], labelItems: { label?: string; count?: number }[]) {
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
    // 优先保留端点更精确且携带 rel_properties 属性定义的模板，避免空属性旧模板遮蔽新模板
    const rank = (relation: GraphRelationDefinition) =>
      (relation.properties.length > 0 ? 10 : 0) + 2 * Number(Boolean(relation.source)) + Number(Boolean(relation.target));
    matches.sort((a, b) => rank(b) - rank(a));
    return matches.filter((relation, index) => matches.findIndex(match => match.code === relation.code) === index);
  };

  // Translation map for category labels (template classes + default dictionary)
  const labelToNameMap = useMemo(() => buildGraphNodeLabelMap(templates), [templates]);

  // Node type options extracted from graph templates + actual data labels
  const nodeTypeOptions = useMemo(() => {
    const typeMap = new Map<string, string>();
    // 默认筛选项「疾病」置首，确保首屏加载前下拉框直接显示中文「疾病」
    typeMap.set('Disease', labelToNameMap['Disease'] || '疾病');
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
    labelItems.forEach(n => {
      if (n.label && !typeMap.has(n.label)) {
        typeMap.set(n.label, labelToNameMap[n.label] || n.label);
      }
    });
    return Array.from(typeMap.entries()).map(([val, lbl]) => ({
      value: val,
      label: lbl,
    }));
  }, [templates, labelItems, labelToNameMap]);

  const propLabelMap = useMemo(() => {
    const map: Record<string, string> = { ...COMMON_PROP_LABELS };
    templates.forEach(t => {
      const payload = (t.payload || {}) as any;
      const nodeClasses = payload.node_classes || payload.nodeClasses || [];
      if (Array.isArray(nodeClasses)) {
        nodeClasses.forEach((nc: any) => {
          const props = nc?.properties;
          if (Array.isArray(props)) {
            props.forEach((prop: any) => {
              const pkey = String(prop?.code || prop?.id || prop?.key || '').trim();
              const pname = String(prop?.name || prop?.label || '').trim();
              if (pkey && pname) map[pkey] = pname;
            });
          }
        });
      }
    });
    return map;
  }, [templates]);

  return { relationDefinitions, relationOptionsFor, labelToNameMap, nodeTypeOptions, propLabelMap };
}
