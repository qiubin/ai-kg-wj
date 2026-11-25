import { readRelationProperties, type RelationPropertyDefinition } from '../../../utils/graphRelationProperties';

export interface PropertyItem {
  name: string;
  code: string;
  order: number;
  field_type: string;
  /** 是否计入节点质量分的内容分母（默认 true；治理/可选字段设为 false）。 */
  required?: boolean;
  display?: string;
  targetClassCode?: string;
  rel_properties?: RelationPropertyDefinition[];
}

// 当前后端/抽取使用新格式 node_classes / relation_templates；
// 页面内部仍沿用旧版单节点编辑模型（code/name/properties/relations），
// 这里做双向映射，旧格式（node_label/node_name/properties[field_type]）也兼容读取。
export interface PageModel {
  code: string;
  name: string;
  /** 图谱结构分类（实体模型）的显示排序，对应业务库 NEO4J_NODE_CLASS.SORT_NO。 */
  order: number;
  /** 分类备注，对应业务库 NEO4J_NODE_CLASS.REMARK。 */
  remark: string;
  /** 模型上级类别，对应业务库 NEO4J_NODE_CLASS.PID；独立于管理分组。 */
  parentCode: string;
  parentName: string;
  properties: PropertyItem[];
  relations: PropertyItem[];
}

export function countModelRelations(relations: PropertyItem[]) {
  const targetClassCodes = new Set(
    relations.map((relation) => relation.targetClassCode?.trim()).filter(Boolean),
  );
  return { relatedClassCount: targetClassCodes.size, relationCount: relations.length };
}

/** 全库去重后的属性定义，供"添加"时选择并回显。 */
export interface PropertyDef {
  key: string;
  name: string;
  code: string;
  field_type: string;
}

export function stripModelSuffix(name: string): string {
  return (name || '').replace(/\s*图谱模型\s*$/, '').trim() || name || '';
}

/** 按 order 升序展示；缺失/非法的保持原始相对顺序。 */
function sortByOrder<T extends { order?: number }>(list: T[]): T[] {
  return list
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const ao = Number(a.item.order);
      const bo = Number(b.item.order);
      const av = Number.isFinite(ao) && ao > 0 ? ao : Number.MAX_SAFE_INTEGER;
      const bv = Number.isFinite(bo) && bo > 0 ? bo : Number.MAX_SAFE_INTEGER;
      return av - bv || a.index - b.index;
    })
    .map(({ item }) => item);
}

/** 展示状态没有消费方，保存时不再写回。 */
export function withoutDisplay<T extends { display?: string }>(item: T): T {
  const next = { ...item };
  delete next.display;
  return next;
}

export const EMPTY_MODEL: PageModel = {
  code: '',
  name: '',
  order: 0,
  remark: '',
  parentCode: 'NODE',
  parentName: '图谱节点标签',
  properties: [],
  relations: [],
};

/** 实体模型的排序 / 备注 / 上级类别，存在 node_classes[0] 上（兼容旧写法）。 */
export function nodeClassMeta(template: any): {
  order: number;
  remark: string;
  parentCode: string;
  parentName: string;
} {
  const nc = Array.isArray(template?.payload?.node_classes) ? template.payload.node_classes[0] : null;
  const rawOrder = Number(nc?.order ?? nc?.sortNo ?? nc?.sort_no);
  const order = Number.isFinite(rawOrder) && rawOrder > 0 ? Math.floor(rawOrder) : 0;
  const remark = String(nc?.remark ?? nc?.description ?? nc?.comment ?? '').trim();
  const parentCode = String(
    nc?.parentClassCode ?? nc?.parent_class_code ?? nc?.parentCode ?? 'NODE',
  ).trim() || 'NODE';
  const parentName = String(
    nc?.parentClassName ?? nc?.parent_class_name ?? nc?.parentName ?? '图谱节点标签',
  ).trim() || '图谱节点标签';
  return { order, remark, parentCode, parentName };
}

/** 按业务库 SORT_NO 升序；没配排序的排后，同序保持接口原顺序（创建时间倒序）。 */
export function sortTemplates(list: any[]): any[] {
  return [...list].sort((a, b) => {
    const av = nodeClassMeta(a).order || Number.MAX_SAFE_INTEGER;
    const bv = nodeClassMeta(b).order || Number.MAX_SAFE_INTEGER;
    return av - bv;
  });
}

export function toPageModel(payload: any): PageModel {
  const { order, remark, parentCode, parentName } = nodeClassMeta({ payload });
  const nc = Array.isArray(payload?.node_classes) ? payload.node_classes[0] : null;
  if (nc) {
    const properties: PropertyItem[] = sortByOrder(
      (nc.properties || []).map((p: any) => ({
        name: p.label || p.name || p.code || p.id || '',
        code: p.code || p.id || '',
        order: Number(p.order) || 0,
        field_type: p.type || p.field_type || 'string',
        required: p.required !== false,
      })),
    );
    const relations: PropertyItem[] = sortByOrder(
      (payload.relation_templates || []).map((r: any) => ({
        name: r.relationName || r.relation_name || r.relationCode || r.relation_code || '',
        code: r.relationCode || r.relation_code || '',
        order: Number(r.order) || 0,
        field_type: 'relation',
        targetClassCode: r.targetClassCode || r.target_class_code || '',
        ...(Array.isArray(r.rel_properties) ? { rel_properties: readRelationProperties(r.rel_properties) } : {}),
      })),
    );
    return {
      code: nc.classCode || nc.class_code || '',
      name: nc.className || nc.class_name || '',
      order,
      remark,
      parentCode,
      parentName,
      properties,
      relations,
    };
  }
  // 旧格式兼容
  const legacy: PropertyItem[] = sortByOrder(
    (payload?.properties || []).map((p: any) => ({
      name: p.name || p.label || '',
      code: p.code || p.id || '',
      order: Number(p.order) || 0,
      field_type: p.field_type || 'string',
      targetClassCode: p.targetClassCode || '',
    })),
  );
  return {
    code: payload?.node_label || '',
    name: payload?.node_name || '',
    order: 0,
    remark: '',
    parentCode: 'NODE',
    parentName: '图谱节点标签',
    properties: legacy.filter(p => p.field_type !== 'relation'),
    relations: legacy.filter(p => p.field_type === 'relation'),
  };
}

export function toPayload(payload: any, model: PageModel, allowEmpty = false): any {
  // 防"整体覆盖式保存"清空模板：model 为空快照（页面状态未就绪/编辑弹窗
  // 未带出内容）时，保留原 payload 的属性与关系，只允许改 code/name。
  // 曾两次把疾病模板的 7 属性/14 关系存成空——保存必须是有意的编辑，
  // 而不是"顺手抹掉没加载出来的内容"。
  // allowEmpty：表单已完整加载（用户在列表里明确删光）时，允许保存空列表。
  const existingClasses = Array.isArray(payload?.node_classes) ? payload.node_classes : [];
  const nc = existingClasses[0] || null;
  const next: any = { ...payload };
  const modelProps = (allowEmpty || model.properties?.length) ? model.properties
    : (nc?.properties || []).map((p: any) => ({
        name: p.label || p.name || p.code || p.id || '',
        code: p.code || p.id || '',
        order: Number(p.order) || 0,
        field_type: p.type || p.field_type || 'string',
        required: p.required !== false,
      }));
  const modelRels = (allowEmpty || model.relations?.length) ? model.relations
    : (payload?.relation_templates || []).map((r: any) => ({
        name: r.relationName || r.relation_name || r.relationCode || r.relation_code || '',
        code: r.relationCode || r.relation_code || '',
        order: Number(r.order) || 0,
        field_type: 'relation',
        targetClassCode: r.targetClassCode || r.target_class_code || '',
        ...(Array.isArray(r.rel_properties) ? { rel_properties: readRelationProperties(r.rel_properties) } : {}),
      }));
  next.node_classes = [
    {
      ...(nc || {}),
      classCode: model.code,
      className: model.name,
      order: Number(model.order) > 0 ? Math.floor(Number(model.order)) : 0,
      parentClassCode: model.parentCode || 'NODE',
      parentClassName: model.parentName || '图谱节点标签',
      properties: modelProps.map((p: PropertyItem) => {
        const old = (nc?.properties || []).find((x: any) => (x.code || x.id) === p.code);
        const typeVal = p.field_type || 'string';
        const out: any = withoutDisplay({
          ...(old || {}),
          id: p.code,
          code: p.code,
          label: p.name,
          name: p.name,
          order: p.order,
          type: typeVal,
          field_type: typeVal,
        });
        if (p.required === false) {
          out.required = false;
        } else {
          delete out.required;
        }
        return out;
      }),
    },
    ...existingClasses.slice(1),
  ];
  const remark = String(model.remark || '').trim();
  if (remark) {
    next.node_classes[0].remark = remark;
  } else {
    delete next.node_classes[0].remark;
  }
  next.relation_templates = modelRels.map((r: PropertyItem) => {
    const old = (payload?.relation_templates || []).find((x: any) =>
      (x.relationCode || x.relation_code) === r.code
      && (!r.targetClassCode || (x.targetClassCode || x.target_class_code || '') === r.targetClassCode),
    ) || (payload?.relation_templates || []).find((x: any) => (x.relationCode || x.relation_code) === r.code);
    const merged: any = withoutDisplay({
      ...(old || {}),
      relationCode: r.code,
      relationName: r.name,
      sourceClassCode: model.code || (old?.sourceClassCode || old?.source_class_code || ''),
      targetClassCode: r.targetClassCode || (old?.targetClassCode || old?.target_class_code || ''),
      order: r.order,
      ...(r.rel_properties && {
        rel_properties: r.rel_properties.map(({ options, ...field }, index) => ({
          ...field,
          code: field.code.trim(),
          name: field.name.trim(),
          order: index + 1,
          ...(field.type === 'select' && options?.length ? { options } : {}),
        })),
      }),
    });
    delete merged.relation_code;
    delete merged.relation_name;
    delete merged.source_class_code;
    delete merged.target_class_code;
    return merged;
  });
  delete next.node_label;
  delete next.node_name;
  delete next.properties;
  return next;
}

/** 手输顺序：正整数才算数，空/非法回退到行位置。 */
export function normalizeOrder(value: unknown, fallback: number) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? Math.floor(number) : fallback;
}

/** 接在现有最大 order 后面。 */
export function nextOrder(list: any[]) {
  return list.reduce((max, item) => Math.max(max, Number(item?.order) || 0), 0) + 1;
}
