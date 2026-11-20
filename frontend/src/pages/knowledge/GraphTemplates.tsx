import { PlusOutlined, EditOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Col, Empty, Input, InputNumber, Row, Space, Typography, message, Modal, Form, Select, Tree, Collapse, Divider } from 'antd';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { listKnowledgeTemplates, saveKnowledgeTemplate, updateKnowledgeTemplate, deleteKnowledgeTemplate, listTemplateGroups, createTemplateGroup, renameTemplateGroup, type GraphTemplateGroup } from '../../api/knowledge';
import { getPromptConfigs } from '../../api/prompts';
import { defaultTemplateGroup, graphTemplateGroup, GRAPH_TEMPLATE_GROUPS } from '../../utils/graphTemplateGroups';
import { readRelationProperties, type RelationPropertyDefinition } from '../../utils/graphRelationProperties';

interface PropertyItem {
  name: string;
  code: string;
  order: number;
  field_type: string;
  display?: string;
  targetClassCode?: string;
  rel_properties?: RelationPropertyDefinition[];
}

// 当前后端/抽取使用新格式 node_classes / relation_templates；
// 页面内部仍沿用旧版单节点编辑模型（code/name/properties/relations），
// 这里做双向映射，旧格式（node_label/node_name/properties[field_type]）也兼容读取。
interface PageModel {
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

/** 全库去重后的属性定义，供"添加"时选择并回显。 */
interface PropertyDef {
  key: string;
  name: string;
  code: string;
  field_type: string;
}

function stripModelSuffix(name: string): string {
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
function withoutDisplay<T extends { display?: string }>(item: T): T {
  const next = { ...item };
  delete next.display;
  return next;
}

const EMPTY_MODEL: PageModel = {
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
function nodeClassMeta(template: any): {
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
function sortTemplates(list: any[]): any[] {
  return [...list].sort((a, b) => {
    const av = nodeClassMeta(a).order || Number.MAX_SAFE_INTEGER;
    const bv = nodeClassMeta(b).order || Number.MAX_SAFE_INTEGER;
    return av - bv;
  });
}

function toPageModel(payload: any): PageModel {
  const { order, remark, parentCode, parentName } = nodeClassMeta({ payload });
  const nc = Array.isArray(payload?.node_classes) ? payload.node_classes[0] : null;
  if (nc) {
    const properties: PropertyItem[] = sortByOrder(
      (nc.properties || []).map((p: any) => ({
        name: p.label || p.name || p.id || '',
        code: p.id || p.code || '',
        order: Number(p.order) || 0,
        field_type: p.type || 'string',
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

function toPayload(payload: any, model: PageModel, allowEmpty = false): any {
  // 防"整体覆盖式保存"清空模板：model 为空快照（页面状态未就绪/编辑弹窗
  // 未带出内容）时，保留原 payload 的属性与关系，只允许改 code/name。
  // 曾两次把疾病模板的 7 属性/14 关系存成空——保存必须是有意的编辑，
  // 而不是"顺手抹掉没加载出来的内容"。
  // allowEmpty：表单已完整加载（用户在列表里明确删光）时，允许保存空列表。
  const nc = Array.isArray(payload?.node_classes) ? payload.node_classes[0] : null;
  const next: any = { ...payload };
  const modelProps = (allowEmpty || model.properties?.length) ? model.properties
    : (nc?.properties || []).map((p: any) => ({
        name: p.label || p.name || p.id || '',
        code: p.id || p.code || '',
        order: Number(p.order) || 0,
        field_type: p.type || 'string',
      }));
  const modelRels = (allowEmpty || model.relations?.length) ? model.relations
    : (payload?.relation_templates || []).map((r: any) => ({
        name: r.relationName || r.relationName || r.relationCode || '',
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
        const old = (nc?.properties || []).find((x: any) => (x.id || x.code) === p.code);
        return withoutDisplay({
          ...(old || {}),
          id: p.code,
          label: p.name,
          order: p.order,
          type: p.field_type || 'string',
        });
      }),
    },
  ];
  const remark = String(model.remark || '').trim();
  if (remark) {
    next.node_classes[0].remark = remark;
  } else {
    delete next.node_classes[0].remark;
  }
  next.relation_templates = modelRels.map((r: PropertyItem) => {
    const old = (payload?.relation_templates || []).find((x: any) => (x.relationCode || x.relation_code) === r.code);
    return withoutDisplay({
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
  });
  delete next.node_label;
  delete next.node_name;
  delete next.properties;
  return next;
}

const RELATION_PROPERTY_TYPES = [
  { value: 'string', label: '文本' },
  { value: 'textarea', label: '长文本' },
  { value: 'number', label: '数字' },
  { value: 'integer', label: '整数' },
  { value: 'boolean', label: '是 / 否' },
  { value: 'select', label: '单选' },
];

function RelationPropertyEditor() {
  return (
    <Form.List name="rel_properties">
      {(fields, { add, remove }) => (
        <>
          {fields.map(({ name, key }) => (
            <div key={key}>
              <Row gutter={8} align="top">
                <Col span={7}>
                  <Form.Item label="属性名称" name={[name, 'name']} rules={[{ required: true, whitespace: true, message: '请输入属性名称' }]}>
                    <Input placeholder="用药说明" />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item label="属性编码" name={[name, 'code']} rules={[
                    { required: true, message: '请输入属性编码' },
                    { pattern: /^[A-Za-z_][A-Za-z0-9_]*$/, message: '使用字母、数字或下划线，首位不能是数字' },
                  ]}>
                    <Input placeholder="usage_note" />
                  </Form.Item>
                </Col>
                <Col span={7}>
                  <Form.Item label="类型" name={[name, 'type']} rules={[{ required: true }]}>
                    <Select options={RELATION_PROPERTY_TYPES} />
                  </Form.Item>
                </Col>
                <Col span={2}>
                  <Button type="text" danger icon={<DeleteOutlined />} aria-label="删除关系属性" onClick={() => remove(name)} style={{ marginTop: 30 }} />
                </Col>
              </Row>
              <Form.Item noStyle shouldUpdate>
                {({ getFieldValue }) => getFieldValue(['rel_properties', name, 'type']) === 'select' && (
                  <Form.Item label="可选值" name={[name, 'options']}>
                    <Select mode="tags" tokenSeparators={[',', '，']} placeholder="输入一个选项并按回车" />
                  </Form.Item>
                )}
              </Form.Item>
            </div>
          ))}
          <Button type="dashed" icon={<PlusOutlined />} onClick={() => add({ type: 'string' })}>添加关系属性</Button>
        </>
      )}
    </Form.List>
  );
}

export function GraphTemplates() {
  const [templates, setTemplates] = useState<any[]>([]);
  const [selectedTemplate, setSelectedTemplate] = useState<any>(null);
  const [selectedGroup, setSelectedGroup] = useState('disease');
  const [groups, setGroups] = useState<GraphTemplateGroup[]>(GRAPH_TEMPLATE_GROUPS);
  const groupOptions = groups.map(group => ({ value: group.id, label: group.name }));
  const templateGroup = (template: any) => graphTemplateGroup(template, groups);
  const [groupModalMode, setGroupModalMode] = useState<'add' | 'edit' | null>(null);
  const [groupSaving, setGroupSaving] = useState(false);
  const [groupForm] = Form.useForm();
  const [expandedKeys, setExpandedKeys] = useState<string[]>(
    ['graph_templates'],
  );
  const [loading, setLoading] = useState(false);
  
  // Basic Info Modal (for left sidebar Add / Edit)
  const [isBasicModalOpen, setIsBasicModalOpen] = useState(false);
  const [basicMode, setBasicMode] = useState<'add' | 'edit'>('add');
  const [basicForm] = Form.useForm();

  // Full Node / Property / Relation Modal (for right side chart clicks)
  const [isItemModalOpen, setIsItemModalOpen] = useState(false);
  const [itemForm] = Form.useForm();
  const [editingItem, setEditingItem] = useState<{ type: 'full_node' | 'property' | 'relation', index?: number } | null>(null);
  const [relationPropertyForm] = Form.useForm();
  const [relationPropertyIndex, setRelationPropertyIndex] = useState<number | null>(null);
  
  const chartRef = useRef<HTMLDivElement>(null);
  // 代码内置的默认提示词：用于预填输入框与「恢复默认」——空文本框+截断示例
  // 是"不知道怎么配置"的根因。
  const [promptDefaults, setPromptDefaults] = useState<Record<string, string>>({});

  const pageModel = useMemo<PageModel | null>(() => {
    if (!selectedTemplate) return null;
    return toPageModel(selectedTemplate.payload || {});
  }, [selectedTemplate]);

  // ── 现有定义库：全部图谱模板的属性并集 ──
  const propertyLibrary = useMemo<PropertyDef[]>(() => {
    const map = new Map<string, PropertyDef>();
    for (const template of templates) {
      for (const nc of template.payload?.node_classes || []) {
        for (const p of nc.properties || []) {
          const code = String(p.id || p.code || '').trim();
          const name = String(p.label || p.name || code || '').trim();
          if (!code && !name) continue;
          const key = `${code}|${name}`;
          if (!map.has(key)) {
            map.set(key, {
              key,
              name,
              code,
              field_type: String(p.type || p.field_type || 'string'),
            });
          }
        }
      }
    }
    return [...map.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'));
  }, [templates]);

  const classOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const template of templates) {
      for (const nc of template.payload?.node_classes || []) {
        const code = String(nc.classCode || nc.class_code || nc.code || '').trim();
        const name = String(nc.className || nc.class_name || nc.name || code || '').trim();
        if (code && !map.has(code)) map.set(code, name);
      }
    }
    return [...map.entries()]
      .map(([value, label]) => ({ value, label: `${label} (${value})` }))
      .sort((a, b) => a.label.localeCompare(b.label, 'zh-Hans-CN'));
  }, [templates]);

  // 添加属性/关系的选择弹窗
  const [addPropOpen, setAddPropOpen] = useState(false);
  const [addPropValues, setAddPropValues] = useState<string[]>([]);
  const [addRelOpen, setAddRelOpen] = useState(false);
  const [addRelTargets, setAddRelTargets] = useState<string[]>([]);

  async function fetchTemplates(selectId?: string) {
    setLoading(true);
    try {
      const [data, groupList] = await Promise.all([listKnowledgeTemplates('graph'), listTemplateGroups()]);
      setGroups(groupList);
      setTemplates(data);
      if (data.length > 0) {
        // 默认选中「排序」后的第一个分类，避免选中的模板落在列表可视区外。
        const ordered = sortTemplates(data);
        const targetId = selectId || selectedTemplate?.id;
        const target = targetId ? data.find(t => t.id === targetId)
          : ordered.find(t => toPageModel(t.payload || {}).code === 'Disease') || ordered[0];
        setSelectedTemplate(target || ordered[0]);
        const group = graphTemplateGroup(target || ordered[0], groupList);
        setExpandedKeys(keys => [...new Set([...keys, 'graph_templates', group])]);
      } else {
        setSelectedTemplate(null);
      }
    } catch (error) {
      message.error('加载图谱模板失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchTemplates();
    getPromptConfigs()
      .then((res) => setPromptDefaults(res.defaults || {}))
      .catch(() => { /* 默认值拿不到时退化为空框（与旧行为一致） */ });
  }, []);

  // --- Basic Actions (Left Sidebar) ---
  /** 新分类默认排序：接在现有最大值后面（业务库按 10/100 递增，这里沿用 +10）。 */
  const nextTemplateOrder = () => {
    const max = templates.reduce((value, template) => Math.max(value, nodeClassMeta(template).order), 0);
    return max > 0 ? max + 10 : 1000;
  };

  const activeGroupId = selectedTemplate ? templateGroup(selectedTemplate) : selectedGroup;
  const activeGroup = groups.find(group => group.id === activeGroupId);

  const openGroupModal = (mode: 'add' | 'edit') => {
    groupForm.setFieldsValue({ name: mode === 'edit' ? activeGroup?.name : '' });
    setGroupModalMode(mode);
  };

  const handleGroupSave = async () => {
    try {
      const { name } = await groupForm.validateFields();
      setGroupSaving(true);
      const saved = groupModalMode === 'edit' && activeGroup
        ? await renameTemplateGroup(activeGroup.id, name.trim())
        : await createTemplateGroup(name.trim());
      setGroups(previous => groupModalMode === 'edit'
        ? previous.map(group => group.id === saved.id ? saved : group)
        : [...previous, saved]);
      setSelectedTemplate(null);
      setSelectedGroup(saved.id);
      setExpandedKeys(keys => [...new Set([...keys, 'graph_templates', saved.id])]);
      setQueryName('');
      setGroupModalMode(null);
      message.success(groupModalMode === 'edit' ? '分类已修改' : '分类已新增');
    } catch (error: any) {
      if (!error?.errorFields) message.error(error?.response?.data?.detail || '分类保存失败，请重试');
    } finally {
      setGroupSaving(false);
    }
  };

  const openBasicAdd = () => {
    setBasicMode('add');
    basicForm.resetFields();
    basicForm.setFieldsValue({
      order: nextTemplateOrder(), remark: '',
      management_group: selectedTemplate ? templateGroup(selectedTemplate) : defaultTemplateGroup(selectedGroup, groups),
    });
    setIsBasicModalOpen(true);
  };

  const openBasicEdit = () => {
    if (!selectedTemplate) return;
    const meta = nodeClassMeta(selectedTemplate);
    setBasicMode('edit');
    basicForm.setFieldsValue({
      name: selectedTemplate.name,
      code: pageModel?.code || '',
      order: meta.order || undefined,
      remark: meta.remark,
      management_group: templateGroup(selectedTemplate),
    });
    setIsBasicModalOpen(true);
  };

  const handleBasicOk = async () => {
    try {
      const values = await basicForm.validateFields();
      const order = normalizeOrder(
        values.order,
        basicMode === 'add' ? nextTemplateOrder() : (pageModel?.order || 0),
      );
      const remark = String(values.remark ?? '').trim();
      if (basicMode === 'add') {
        const payload = {
          management_group: values.management_group,
          node_classes: [{
            classCode: values.code,
            className: stripModelSuffix(values.name),
            order,
            ...(remark ? { remark } : {}),
            parentClassCode: 'NODE',
            parentClassName: '图谱节点标签',
            properties: [],
          }],
          relation_templates: [],
        };
        const created = await saveKnowledgeTemplate(values.name, 'graph', payload);
        message.success('新增成功');
        setIsBasicModalOpen(false);
        fetchTemplates(created.id);
      } else {
        const model = pageModel || EMPTY_MODEL;
        const payload = toPayload(selectedTemplate.payload || {}, {
          ...model,
          code: values.code,
          name: stripModelSuffix(values.name),
          order,
          remark,
        });
        payload.management_group = values.management_group;
        await updateKnowledgeTemplate(selectedTemplate.id, values.name, 'graph', payload);
        message.success('基本信息修改成功');
        setIsBasicModalOpen(false);
        fetchTemplates(selectedTemplate.id);
      }
    } catch (error: any) {
      if (!error?.errorFields) message.error(error?.response?.data?.detail || '保存失败，请重试');
    }
  };

  // --- Full Node Actions (Right Side Chart) ---
  const openFullNodeEditor = () => {
    if (!selectedTemplate) return;
    const payload = selectedTemplate.payload || {};
    const model = pageModel || EMPTY_MODEL;
    const promptConfig = payload.prompt_config || {};
    setEditingItem({ type: 'full_node' });
    // 预填"当前生效"的提示词（模板覆盖值，否则全局默认），让用户看着默认值改
    itemForm.setFieldsValue({
      name: selectedTemplate.name,
      code: model.code,
      node_properties: model.properties,
      node_relations: model.relations,
      prompt_system: promptConfig.system ?? promptDefaults.graph_system ?? '',
      prompt_instruction: promptConfig.instruction ?? promptDefaults.graph_instruction ?? '',
      few_shot_examples: promptConfig.few_shot_examples || [],
    });
    setIsItemModalOpen(true);
  };

  const openPropOrRelEditor = (idx: number, propType: 'property' | 'relation') => {
    if (!selectedTemplate) return;
    const model = pageModel || EMPTY_MODEL;
    const list = propType === 'relation' ? model.relations : model.properties;
    const prop = list[idx];
    setEditingItem({ type: propType, index: idx });
    itemForm.resetFields();
    itemForm.setFieldsValue(propType === 'relation' ? { ...prop, rel_properties: prop.rel_properties || [] } : prop);
    setIsItemModalOpen(true);
  };

  const openRelationProperties = (index: number) => {
    const relation = itemForm.getFieldValue(['node_relations', index]);
    relationPropertyForm.resetFields();
    relationPropertyForm.setFieldValue('rel_properties', readRelationProperties(relation?.rel_properties));
    setRelationPropertyIndex(index);
  };

  const saveRelationProperties = async () => {
    const values = await relationPropertyForm.validateFields().catch(() => undefined);
    if (!values || relationPropertyIndex === null) return;
    itemForm.setFieldValue(['node_relations', relationPropertyIndex, 'rel_properties'], values.rel_properties || []);
    setRelationPropertyIndex(null);
  };

  const handleDeleteTemplate = () => {
    if (!selectedTemplate) return;
    Modal.confirm({
      title: '确认删除',
      content: `确定要删除模板 "${selectedTemplate.name}" 吗？`,
      onOk: async () => {
        try {
          await deleteKnowledgeTemplate(selectedTemplate.id);
          message.success('删除成功');
          setSelectedTemplate(null);
          fetchTemplates();
        } catch (error) {
          message.error('删除失败');
        }
      }
    });
  };

  // ── 添加属性：先选现有定义，选中即回显编码/类型 ──
  // 添加关系：选目标节点类型，自动生成关系名/编码（来源类恒为当前模板）。
  const nextOrder = (list: any[]) =>
    list.reduce((max, item) => Math.max(max, Number(item?.order) || 0), 0) + 1;

  /** 手输顺序：正整数才算数，空/非法回退到行位置。 */
  const normalizeOrder = (value: unknown, fallback: number) => {
    const number = Number(value);
    return Number.isFinite(number) && number > 0 ? Math.floor(number) : fallback;
  };

  const openAddProperty = () => {
    setAddPropValues([]);
    setAddPropOpen(true);
  };

  const openAddRelation = () => {
    setAddRelTargets([]);
    setAddRelOpen(true);
  };

  const handleAddProperties = () => {
    const current = (itemForm.getFieldValue('node_properties') || []) as PropertyItem[];
    const codes = new Set(current.map((item) => item.code).filter(Boolean));
    const names = new Set(current.map((item) => item.name).filter(Boolean));
    let order = nextOrder(current);
    let skipped = 0;
    const nextList = [...current];
    for (const value of addPropValues) {
      const def = propertyLibrary.find((item) => item.key === value);
      const name = String(def?.name || value || '').trim();
      const code = String(def?.code || '').trim();
      if (!name || names.has(name) || (code && codes.has(code))) {
        skipped += 1;
        continue;
      }
      nextList.push({
        name,
        code,
        field_type: def?.field_type || 'string',
        order: order++,
      });
      names.add(name);
      if (code) codes.add(code);
    }
    if (nextList.length === current.length) {
      message.warning('没有可添加的属性：名称或编码已存在');
      return;
    }
    itemForm.setFieldValue('node_properties', nextList);
    message.success(
      `已添加 ${nextList.length - current.length} 个属性` +
        (skipped ? `，跳过 ${skipped} 个重复项` : ''),
    );
    setAddPropOpen(false);
    setAddPropValues([]);
  };

  const handleAddRelations = () => {
    const current = (itemForm.getFieldValue('node_relations') || []) as PropertyItem[];
    const currentCode = String(pageModel?.code || '').trim();
    const existingTargets = new Set(
      current.map((item) => String(item.targetClassCode || '').trim()).filter(Boolean),
    );
    const codes = new Set(current.map((item) => item.code).filter(Boolean));
    const names = new Set(current.map((item) => item.name).filter(Boolean));
    let order = nextOrder(current);
    let skipped = 0;
    const nextList = [...current];
    for (const target of addRelTargets) {
      const targetCode = String(target || '').trim();
      if (!targetCode || existingTargets.has(targetCode)) {
        skipped += 1;
        continue;
      }
      const option = classOptions.find((item) => item.value === targetCode);
      const baseName =
        (option?.label || targetCode).replace(/\s*\([^)]*\)\s*$/, '') || targetCode;
      let name = baseName;
      if (names.has(name)) name = `${baseName}（${targetCode}）`;
      // 关系编码按"当前类_HAS_目标类"生成，避免把别的类的关系码复制过来；
      // 生成后仍可在表格里改。
      let code = `${currentCode || 'RELATION'}_HAS_${targetCode}`.toUpperCase();
      let suffix = 2;
      while (codes.has(code)) {
        code = `${currentCode || 'RELATION'}_HAS_${targetCode}_${suffix}`.toUpperCase();
        suffix += 1;
      }
      nextList.push({
        name,
        code,
        targetClassCode: targetCode,
        field_type: 'relation',
        order: order++,
      });
      existingTargets.add(targetCode);
      codes.add(code);
      names.add(name);
    }
    if (nextList.length === current.length) {
      message.warning('没有可添加的关系：所选目标类型已存在关系');
      return;
    }
    itemForm.setFieldValue('node_relations', nextList);
    message.success(
      `已添加 ${nextList.length - current.length} 条关系` +
        (skipped ? `，跳过 ${skipped} 个已存在目标类型` : ''),
    );
    setAddRelOpen(false);
    setAddRelTargets([]);
  };

  const handleItemOk = async () => {
    try {
      const values = await itemForm.validateFields();
      const currentPayload = selectedTemplate.payload || {};
      const model = toPageModel(currentPayload);
      let payloadToSave: any = currentPayload;

      let templateNameToSave = selectedTemplate.name;

      if (editingItem?.type === 'full_node') {
        templateNameToSave = stripModelSuffix(values.name);
        const existingProps = model.properties;
        const existingRels = model.relations;
        model.code = values.code;
        model.name = stripModelSuffix(values.name);

        // 折叠面板未打开时 Form.List 不会挂载，validateFields() 里就没有对应字段。
        // 这种"没碰过"的面板必须保留原数据，不能当作用户清空。
        const propsTouched = Array.isArray(values.node_properties);
        const editedRelations = itemForm.getFieldValue('node_relations');
        const relsTouched = Array.isArray(values.node_relations) && Array.isArray(editedRelations);
        model.properties = propsTouched
          ? values.node_properties.map((p: any, index: number) => {
              const old = existingProps.find(x => x.code === p.code);
              return withoutDisplay({
                ...(old || {}),
                ...p,
                order: normalizeOrder(p.order, index + 1),
                field_type: p.field_type || 'string',
              }) as PropertyItem;
            })
          : existingProps;
        model.relations = relsTouched
          ? editedRelations.map((r: PropertyItem, index: number) => {
              const old = existingRels.find(x => x.code === r.code);
              return withoutDisplay({
                ...(old || {}),
                ...r,
                order: normalizeOrder(r.order, index + 1),
                field_type: 'relation',
                targetClassCode: String(r.targetClassCode || '').trim(),
              }) as PropertyItem;
            })
          : existingRels;

        // 保存前校验：编码/名称不重复；目标类型必须能在某个模板里找到。
        const duplicateMessage = (items: PropertyItem[], label: string) => {
          const codes = new Set<string>();
          const names = new Set<string>();
          for (const item of items) {
            const code = String(item.code || '').trim();
            const name = String(item.name || '').trim();
            if (!code || !name) return `${label}存在空的名称或编码`;
            if (codes.has(code)) return `${label}编码重复：${code}`;
            if (names.has(name)) return `${label}名称重复：${name}`;
            codes.add(code);
            names.add(name);
          }
          return '';
        };
        const propertyError = duplicateMessage(model.properties, '属性');
        if (propertyError) {
          message.error(propertyError);
          return;
        }
        const relationError = duplicateMessage(model.relations, '关系');
        if (relationError) {
          message.error(relationError);
          return;
        }
        const classCodes = new Set(classOptions.map(option => option.value));
        const badTarget = model.relations.find(
          relation => relation.targetClassCode && !classCodes.has(relation.targetClassCode),
        );
        if (badTarget) {
          message.error(
            `目标类型不存在：${badTarget.targetClassCode}（请先在某个模板里定义该类）`,
          );
          return;
        }
        payloadToSave = toPayload(currentPayload, model, true);
        // 提示词面板同样可能没打开：没碰过就保留模板里已有的 prompt_config，
        // 不能因为表单里没有字段就删掉覆盖值。
        const promptTouched =
          values.prompt_system !== undefined ||
          values.prompt_instruction !== undefined ||
          Array.isArray(values.few_shot_examples);
        if (promptTouched) {
          // Build prompt_config：与默认值相同即视为"未覆盖"（这样默认提示词日后
          // 升级仍能生效），只有真正改过的内容才落到模板上。
          const promptConfig: Record<string, unknown> = {};
          const systemVal = String(values.prompt_system ?? '').trim();
          const instructionVal = String(values.prompt_instruction ?? '').trim();
          if (systemVal && systemVal !== (promptDefaults.graph_system ?? '').trim()) {
            promptConfig.system = systemVal;
          }
          if (instructionVal && instructionVal !== (promptDefaults.graph_instruction ?? '').trim()) {
            promptConfig.instruction = instructionVal;
          }
          if (values.few_shot_examples?.length) {
            promptConfig.few_shot_examples = values.few_shot_examples.filter(
              (ex: any) => ex && (ex.input || ex.output)
            );
          }
          if (Object.keys(promptConfig).length > 0) {
            payloadToSave.prompt_config = promptConfig;
          } else {
            delete payloadToSave.prompt_config;
          }
        }
      } else if ((editingItem?.type === 'property' || editingItem?.type === 'relation') && editingItem.index !== undefined) {
        if (editingItem.type === 'relation') {
          const target = String(values.targetClassCode || '').trim();
          if (target && !classOptions.some(option => option.value === target)) {
            message.error(`目标类型不存在：${target}（请先在某个模板里定义该类）`);
            return;
          }
          const old = model.relations[editingItem.index] || {};
          model.relations[editingItem.index] = withoutDisplay({
            ...old,
            ...values,
            field_type: 'relation',
            targetClassCode: target,
          }) as PropertyItem;
        } else {
          const old = model.properties[editingItem.index] || {};
          model.properties[editingItem.index] = withoutDisplay({
            ...old,
            ...values,
          }) as PropertyItem;
        }
        payloadToSave = toPayload(currentPayload, model);
      }

      await updateKnowledgeTemplate(selectedTemplate.id, templateNameToSave, 'graph', payloadToSave);
      message.success('保存成功');
      setIsItemModalOpen(false);
      fetchTemplates(selectedTemplate.id);
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: unknown } } } | null)
        ?.response?.data?.detail;
      message.error(typeof detail === 'string' && detail ? `保存失败：${detail}` : '保存失败，请检查表单');
    }
  };

  // ECharts render logic
  useEffect(() => {
    const element = chartRef.current;
    if (!element || !selectedTemplate) return;
    let chart: echarts.ECharts | undefined;

    const model = pageModel || EMPTY_MODEL;
    const spokes = [
      ...model.properties.map((p, i) => ({ ...p, __kind: 'property', __index: i })),
      ...model.relations.map((r, i) => ({ ...r, __kind: 'relation', __index: i })),
    ];
    const rootName = selectedTemplate.name || '未命名节点';

    const eNodes: any[] = [
      {
        id: 'root',
        name: rootName.replace(' 图谱模型', '').replace('图谱模型', ''), // 显示短名字
        symbol: 'circle',
        symbolSize: 100,
        itemStyle: { color: '#ee6666', borderColor: '#ea5455', borderWidth: 2, shadowBlur: 10, shadowColor: 'rgba(238, 102, 102, 0.3)' },
        label: { fontSize: 16, fontWeight: 'bold', color: '#fff' }
      }
    ];

    const eLinks: any[] = [];

    spokes.forEach((p, idx) => {
      const isRelation = p.__kind === 'relation';

      // 关系：菱形 (diamond), 柔和黄绿色 或 柔和紫色
      // 属性：圆角矩形 (roundRect), 柔和蓝色
      const color = isRelation ? '#fac858' : '#73c0de';
      const borderColor = isRelation ? '#f8b422' : '#5ab1ef';
      const fontColor = isRelation ? '#333' : '#fff';
      const symbol = isRelation ? 'diamond' : 'roundRect';
      const symbolSize = isRelation ? 70 : [90, 36];

      eNodes.push({
        id: `prop_${idx}`,
        name: p.name,
        symbol: symbol,
        symbolSize: symbolSize,
        itemStyle: { color: color, borderColor: borderColor, borderWidth: 1, shadowBlur: 6, shadowColor: 'rgba(0,0,0,0.1)', borderRadius: 4 },
        label: { fontSize: 13, fontWeight: 'normal', width: 80, overflow: 'truncate', color: fontColor }
      });

      eLinks.push({
        source: 'root',
        target: `prop_${idx}`,
        tooltip: { show: false },
        emphasis: { disabled: true },
        lineStyle: {
          color: isRelation ? '#fac858' : '#a0c5e8',
          width: isRelation ? 2 : 1.5,
          type: isRelation ? 'dashed' : 'solid'
        }
      });
    });

    const option = {
      tooltip: {
        formatter: '{b}'
      },
      animation: false,
      series: [
        {
          type: 'graph',
          layout: 'force',
          data: eNodes,
          links: eLinks,
          roam: true,
          label: {
            show: true,
            position: 'inside',
            formatter: '{b}',
            color: '#fff'
          },
          force: {
            repulsion: 1500,
            edgeLength: [120, 250],
            layoutAnimation: false
          }
        }
      ]
    };

    const fitToCanvas = (chart: echarts.ECharts) => {
      const width = chart.getWidth();
      const height = chart.getHeight();
      const padding = 16;
      if (width <= padding * 2 || height <= padding * 2) return;

      // 缩放连线和节点的间距，节点本身的缩放比例由 ECharts 决定，复测实际边界。
      for (let attempt = 0; attempt < 3; attempt++) {
        const bounds = chart.getZr().storage.getDisplayList(true).reduce<echarts.graphic.BoundingRect | null>(
          (combined, item) => {
            const rect = item.getPaintRect();
            if (!combined) return rect.clone();
            combined.union(rect);
            return combined;
          }, null,
        );
        if (!bounds || (bounds.x >= padding && bounds.y >= padding &&
            bounds.x + bounds.width <= width - padding && bounds.y + bounds.height <= height - padding)) return;

        const centerX = width / 2;
        const centerY = height / 2;
        chart.dispatchAction({
          type: 'graphRoam',
          seriesIndex: 0,
          dx: centerX - bounds.x - bounds.width / 2,
          dy: centerY - bounds.y - bounds.height / 2,
          zoom: Math.min(1, (width - padding * 2) / bounds.width, (height - padding * 2) / bounds.height),
          originX: centerX,
          originY: centerY,
        });
      }
    };

    const editFromChart = (params: echarts.ECElementEvent) => {
      if (params.dataType === 'node' && params.data) {
        chart?.dispatchAction({ type: 'hideTip' });
        const data = params.data as any;
        const nodeId = data.id as string;
        if (nodeId === 'root') {
          openFullNodeEditor();
        } else if (nodeId.startsWith('prop_')) {
          const idx = parseInt(nodeId.split('_')[1], 10);
          const item = spokes[idx];
          if (item) openPropOrRelEditor(item.__index, item.__kind as 'property' | 'relation');
        }
      }
    };

    const updateCanvas = () => {
      const { clientWidth, clientHeight } = element;
      if (clientWidth <= 32 || clientHeight <= 32) return;
      if (!chart) {
        chart = echarts.init(element);
        chart.setOption(option);
        chart.on('click', editFromChart);
      } else {
        if (clientWidth === chart.getWidth() && clientHeight === chart.getHeight()) return;
        chart.dispatchAction({ type: 'hideTip' });
        chart.resize();
      }
      fitToCanvas(chart);
    };
    updateCanvas();
    const observer = new ResizeObserver(updateCanvas);
    observer.observe(element);
    return () => {
      observer.disconnect();
      chart?.dispose();
    };
  }, [selectedTemplate, pageModel]);

  // 分组仅用于管理展示，模型定义仍由全库共享，关联类型不复制。
  const [queryName, setQueryName] = useState('');
  const orderedTemplates = useMemo(() => sortTemplates(templates), [templates]);
  const search = queryName.trim().toLowerCase();
  const categoryNodes = groups.map(group => {
    const matched = orderedTemplates.filter(t => templateGroup(t) === group.id &&
      (!search || `${group.name} ${t.name} ${toPageModel(t.payload || {}).code}`.toLowerCase().includes(search)));
    return {
      title: `${group.name}（${matched.length}）`, key: group.id,
      children: matched.map(t => ({ title: stripModelSuffix(t.name), key: t.id, isLeaf: true })),
    };
  }).filter(group => !search || group.children.length > 0 ||
    groups.find(definition => definition.id === group.key)?.name.includes(queryName.trim()));
  const treeData = [{
    title: <span style={{ fontWeight: 600 }}>图谱模板</span>, key: 'graph_templates',
    children: categoryNodes,
  }];

  // 按「排序」后选中项可能落在可视区外，切换/搜索后滚动到可见位置。
  useEffect(() => {
    const node =
      document.querySelector('.sidebar-tree .ant-tree-treenode-selected') ||
      document.querySelector('.sidebar-tree .ant-tree-node-selected');
    node?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [selectedTemplate, queryName]);

  const rootSelected = !selectedTemplate && selectedGroup === 'graph_templates';
  const selectedGroupName = rootSelected ? '图谱模板'
    : groups.find(group => group.id === selectedGroup)?.name || '疾病';
  const handleAdd = () => rootSelected ? openGroupModal('add') : openBasicAdd();
  const handleEdit = () => selectedTemplate ? openBasicEdit() : openGroupModal('edit');

  return (
    <Row gutter={0} style={{ height: 'calc(100vh - 120px)', margin: 0, background: '#f5f5f5', overflow: 'hidden' }}>
      <Col span={5} style={{ height: '100%', background: '#fff', borderRight: '1px solid #e8e8e8', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <div style={{ padding: '16px', borderBottom: '1px solid #f0f0f0', background: '#ffffff' }}>
          <Input 
            prefix={<PlusOutlined style={{ display: 'none' }} />} // Just a placeholder trick to use prefix later if needed
            value={queryName} 
            onChange={e => setQueryName(e.target.value)} 
            placeholder="搜索图谱模板..." 
            allowClear
            style={{ borderRadius: 6 }}
          />
        </div>
        <div style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden', padding: '12px 8px' }}>
          {!loading ? (
            <Tree
              className="sidebar-tree"
              blockNode
              treeData={treeData}
              expandedKeys={search ? ['graph_templates', ...groups.map(group => group.id)] : expandedKeys}
              onExpand={keys => setExpandedKeys(keys.map(String))}
              selectedKeys={selectedTemplate ? [selectedTemplate.id] : [selectedGroup]}
              onSelect={(selectedKeys) => {
                if (selectedKeys.length > 0) {
                  const t = templates.find(x => x.id === selectedKeys[0]);
                    if (t) {
                      setSelectedTemplate(t);
                    } else {
                      setSelectedTemplate(null);
                      setSelectedGroup(String(selectedKeys[0]));
                    }
                  }
                }}
                style={{ fontSize: 14 }}
              />
            ) : (
              <div style={{ textAlign: 'center', color: '#999', marginTop: 50 }}>加载中...</div>
            )}
          </div>
        <div style={{ padding: '12px', borderTop: '1px solid #f0f0f0', display: 'flex', justifyContent: 'center', background: '#ffffff' }}>
          <Space wrap>
            <Button type="primary" size="small" icon={<PlusOutlined />} onClick={handleAdd}>新增</Button>
            <Button size="small" icon={<EditOutlined />} onClick={handleEdit} disabled={!selectedTemplate && !activeGroup}>修改</Button>
            <Button danger size="small" type="text" icon={<DeleteOutlined />} onClick={handleDeleteTemplate} disabled={!selectedTemplate}>删除</Button>
          </Space>
        </div>
      </Col>
      
      <Col span={19} style={{ height: '100%', display: 'flex', flexDirection: 'column', padding: '16px' }}>
        <div style={{ background: '#fff', flex: 1, borderRadius: '8px', boxShadow: '0 2px 8px rgba(0,0,0,0.05)', position: 'relative' }}>
          {!selectedTemplate ? (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#999' }}>
              <Empty description={<><Typography.Text strong>{selectedGroupName}</Typography.Text><br />{rootSelected
                ? '点击「新增」建立分类。'
                : '点击「新增」添加模型，点击「修改」更改当前分类名称。'}</>} />
            </div>
          ) : (
            <>
              <div style={{ position: 'absolute', top: 16, left: 16, zIndex: 10 }}>
                <Button icon={<EditOutlined />} onClick={openFullNodeEditor}>编辑节点与关系</Button>
              </div>
              <div ref={chartRef} style={{ position: 'absolute', inset: 0 }}></div>
            </>
          )}
        </div>
      </Col>

      <Modal title={groupModalMode === 'edit' ? '修改分类' : '新增分类'} open={groupModalMode !== null}
        onOk={handleGroupSave} onCancel={() => setGroupModalMode(null)} confirmLoading={groupSaving}
        okText="保存" cancelText="取消">
        <Form form={groupForm} layout="vertical">
          <Form.Item name="name" label="分类名称" rules={[{ required: true, whitespace: true, message: '请输入分类名称' }, { max: 40, message: '最多 40 个字符' }]}>
            <Input maxLength={40} placeholder="如：中医、疾病、康复" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Basic Edit Modal (Left Sidebar Add/Edit) */}
      <Modal 
        title={basicMode === 'add' ? "新增实体模型基本信息" : "修改实体模型基本信息"} 
        open={isBasicModalOpen} 
        onOk={handleBasicOk} 
        onCancel={() => setIsBasicModalOpen(false)}
        width={820}
        okText="确定"
        cancelText="取消"
        destroyOnClose
      >
        <Form
          form={basicForm}
          layout="horizontal"
          labelCol={{ flex: '96px' }}
          wrapperCol={{ flex: 1 }}
          colon={false}
        >
          <Form.Item name="management_group" label="所属分类" rules={[{ required: true, message: '请选择所属分类' }]}>
            <Select options={groupOptions} />
          </Form.Item>
          <Row gutter={24}>
            <Col span={12}>
              <Form.Item name="name" label="实体名称" rules={[{ required: true }]}>
                <Input placeholder="如：疾病（无需加「 图谱模型」）" />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="code" label="实体编号" rules={[{ required: true }]}>
                <Input placeholder="如：Disease" />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={24}>
            <Col span={12}>
              <Form.Item
                name="order"
                label="排序"
                tooltip="数字越小越靠前；留空则排在最后。"
              >
                <InputNumber min={0} step={10} placeholder="如 1000" style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item name="remark" label="备注">
            <Input.TextArea
              rows={4}
              maxLength={500}
              showCount
              placeholder="补充说明，如模板编号、用途、口径（可选）"
            />
          </Form.Item>
        </Form>
      </Modal>

      {/* Full Item Modal */}
      <Modal 
        title={
          editingItem?.type === 'full_node' ? '编辑图谱节点标签 (查看全部)' :
          editingItem?.type === 'relation' ? '编辑关系字段' : '编辑属性字段'
        } 
        open={isItemModalOpen} 
        onOk={handleItemOk} 
        onCancel={() => setIsItemModalOpen(false)} 
        width={editingItem?.type === 'full_node' ? 900 : 500}
        destroyOnClose
        okText="保存"
      >
        <Form form={itemForm} layout="vertical">
          { editingItem?.type === 'full_node' && (
            <>
              <Row gutter={16}>
                <Col span={12}>
                  <Form.Item name="name" label="实体名称 (如: 疾病)" rules={[{ required: true }]}>
                    <Input placeholder="输入中文名称，无需加「 图谱模型」" />
                  </Form.Item>
                </Col>
                <Col span={12}>
                  <Form.Item name="code" label="实体编号 (如: Disease)" rules={[{ required: true }]}>
                    <Input placeholder="输入英文编号" />
                  </Form.Item>
                </Col>
              </Row>

              <Collapse defaultActiveKey={[]} ghost style={{ marginTop: 16 }}>
                <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#1677ff' }}>节点属性</Typography.Text>} key="1" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginBottom: 16, background: '#fafafa' }}>
                  <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                    <Col span={6}>名称</Col>
                    <Col span={6}>字段编号 (Code)</Col>
                    <Col span={3}>顺序</Col>
                    <Col span={6}>类型</Col>
                    <Col span={1}></Col>
                  </Row>
                  <Form.List name="node_properties">
                    {(fields, { remove }) => (
                      <>
                        {fields.map(({ key, name, ...restField }) => (
                          <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                            <Col span={6}>
                              <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="属性名称" />
                              </Form.Item>
                            </Col>
                            <Col span={6}>
                              <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '编码必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="英文字段名" />
                              </Form.Item>
                            </Col>
                            <Col span={3}>
                              <Form.Item {...restField} name={[name, 'order']} rules={[{ required: true, message: '序号必填' }]} style={{ marginBottom: 0 }}>
                                <InputNumber min={1} placeholder="序号" style={{ width: '100%' }} />
                              </Form.Item>
                            </Col>
                            <Col span={6}>
                              <Form.Item {...restField} name={[name, 'field_type']} initialValue="string" style={{ marginBottom: 0 }}>
                                <Select style={{ width: '100%' }}>
                                  <Select.Option value="string">文本</Select.Option>
                                  <Select.Option value="textarea">多行文本</Select.Option>
                                  <Select.Option value="select">下拉单选</Select.Option>
                                  <Select.Option value="number">数字</Select.Option>
                                </Select>
                              </Form.Item>
                            </Col>
                            <Col span={1} style={{ textAlign: 'center' }}>
                              <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                            </Col>
                          </Row>
                        ))}
                        <Button type="dashed" onClick={openAddProperty} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                          添加节点属性
                        </Button>
                        <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 6 }}>
                          从现有属性中选择会自动回填编码/类型；输入新名称则编码留空，保存前需补齐。
                        </Typography.Text>
                      </>
                    )}
                  </Form.List>
                </Collapse.Panel>

                <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#52c41a' }}>节点关系</Typography.Text>} key="2" style={{ border: '1px solid #e8e8e8', borderRadius: 8, background: '#fafafa' }}>
                  <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                    <Col span={4}>名称</Col>
                    <Col span={5}>字段编号 (Code)</Col>
                    <Col span={3}>顺序</Col>
                    <Col span={7}>目标类型</Col>
                    <Col span={4}>属性</Col>
                    <Col span={1}></Col>
                  </Row>
                  <Form.List name="node_relations">
                    {(fields, { remove }) => (
                      <>
                        {fields.map(({ key, name, ...restField }) => (
                          <Row key={key} gutter={8} align="middle" style={{ marginBottom: 12 }}>
                            <Col span={4}>
                              <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="关系名称" />
                              </Form.Item>
                            </Col>
                            <Col span={5}>
                              <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '编码必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="英文关系名" />
                              </Form.Item>
                            </Col>
                            <Col span={3}>
                              <Form.Item {...restField} name={[name, 'order']} rules={[{ required: true, message: '序号必填' }]} style={{ marginBottom: 0 }}>
                                <InputNumber min={1} placeholder="序号" style={{ width: '100%' }} />
                              </Form.Item>
                            </Col>
                            <Col span={7}>
                              <Form.Item {...restField} name={[name, 'targetClassCode']} style={{ marginBottom: 0 }}>
                                <Select
                                  allowClear
                                  showSearch
                                  optionFilterProp="label"
                                  placeholder="选择目标类型（留空=不限）"
                                  options={classOptions}
                                />
                              </Form.Item>
                            </Col>
                            <Col span={4}>
                              <Button size="small" onClick={() => openRelationProperties(name)}>关系属性</Button>
                            </Col>
                            <Col span={1} style={{ textAlign: 'center' }}>
                              <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                            </Col>
                          </Row>
                        ))}
                        <Button type="dashed" onClick={openAddRelation} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                          添加节点关系
                        </Button>
                        <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 6 }}>
                          添加时选择目标节点类型，关系名/编码自动生成；保存前可在本行调整。
                        </Typography.Text>
                      </>
                    )}
                  </Form.List>
                </Collapse.Panel>

                <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#722ed1' }}>提示词配置 (Prompt)</Typography.Text>} key="3" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginTop: 16, background: '#fafafa' }}>
                  <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
                    下方已预填<b>当前生效</b>的提示词（模板未覆盖时为系统默认）。直接在此修改即可覆盖；
                    改回与默认一致则视为未覆盖（日后默认升级仍生效）。
                  </Typography.Paragraph>
                  <Typography.Paragraph type="secondary" style={{ marginBottom: 16, padding: '8px 12px', background: '#fff7e6', border: '1px solid #ffe7ba', borderRadius: 6 }}>
                    覆盖范围：<b>属性 / 关系抽取</b>的系统指令与抽取指令。实体识别的类型判定规则由模板结构
                    （节点类型 + 关系类型）自动生成，无需在此配置；「文档内容」「实体类型定义」「关系类型定义」
                    也由系统自动拼接，删掉也不影响。
                  </Typography.Paragraph>
                  <Form.Item
                    name="prompt_system"
                    label={<Space>系统指令 (System Prompt)<Button size="small" type="link" onClick={() => itemForm.setFieldValue('prompt_system', promptDefaults.graph_system ?? '')}>恢复默认</Button></Space>}
                    tooltip="定义 LLM 的角色和通用规则"
                  >
                    <Input.TextArea rows={5} placeholder="留空使用系统默认" />
                  </Form.Item>
                  <Form.Item
                    name="prompt_instruction"
                    label={<Space>抽取指令 (Instruction)<Button size="small" type="link" onClick={() => itemForm.setFieldValue('prompt_instruction', promptDefaults.graph_instruction ?? '')}>恢复默认</Button></Space>}
                    tooltip="定义输出格式和抽取要求"
                  >
                    <Input.TextArea rows={6} placeholder="留空使用系统默认" />
                  </Form.Item>

                  <Divider plain>Few-shot 示例</Divider>
                  <Form.List name="few_shot_examples">
                    {(fields, { add, remove }) => (
                      <>
                        {fields.map(({ key, name, ...restField }) => (
                          <div key={key} style={{ marginBottom: 12, padding: 12, background: '#fff', border: '1px solid #f0f0f0', borderRadius: 6, position: 'relative' }}>
                            <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', position: 'absolute', top: 8, right: 8 }} />
                            <Form.Item {...restField} name={[name, 'input']} label="输入文档片段" style={{ marginBottom: 8 }}>
                              <Input.TextArea rows={2} placeholder="示例输入文本" />
                            </Form.Item>
                            <Form.Item {...restField} name={[name, 'output']} label="期望输出 (JSON)" style={{ marginBottom: 0 }}>
                              <Input.TextArea rows={2} placeholder='示例输出，如 {"nodes": [...], "relationships": [...]}' />
                            </Form.Item>
                          </div>
                        ))}
                        <Button type="dashed" onClick={() => add()} block icon={<PlusOutlined />} size="small">
                          添加示例
                        </Button>
                      </>
                    )}
                  </Form.List>
                </Collapse.Panel>
              </Collapse>
            </>
          )}

          { (editingItem?.type === 'property' || editingItem?.type === 'relation') && (
            <>
              <Form.Item name="name" label={editingItem?.type === 'relation' ? '关系名称' : '属性名称'} rules={[{ required: true, message: '必填' }]}>
                <Input placeholder="名称" />
              </Form.Item>
              <Form.Item name="code" label="英文字段名/编号" rules={[{ required: true, message: '必填' }]}>
                <Input placeholder="code" />
              </Form.Item>
              <Row gutter={16}>
                <Col span={8}>
                  <Form.Item name="order" label="顺序" rules={[{ required: true, message: '必填' }]}>
                    <InputNumber min={1} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col span={16}>
                  {editingItem?.type === 'relation' ? (
                    <Form.Item
                      name="targetClassCode"
                      label="目标类型"
                      tooltip="关系指向的节点类型编码，如 Symptom / Drug / Check；留空表示不限"
                    >
                      <Select
                        allowClear
                        showSearch
                        optionFilterProp="label"
                        placeholder="选择目标类型（留空=不限）"
                        options={classOptions}
                      />
                    </Form.Item>
                  ) : (
                    <Form.Item name="field_type" label="类型">
                      <Select>
                        <Select.Option value="string">文本</Select.Option>
                        <Select.Option value="textarea">文本域</Select.Option>
                        <Select.Option value="select">下拉单选</Select.Option>
                        <Select.Option value="number">数字</Select.Option>
                      </Select>
                    </Form.Item>
                  )}
                </Col>
              </Row>
              {editingItem?.type === 'relation' && (
                <>
                  <Divider titlePlacement="start">关系属性</Divider>
                  <RelationPropertyEditor />
                </>
              )}
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                数字越小越靠前；新增时默认接在末尾，可在此或列表里直接改。
              </Typography.Text>
            </>
          )}
        </Form>

        <Modal
          title={relationPropertyIndex === null ? '关系属性'
            : `关系属性 · ${itemForm.getFieldValue(['node_relations', relationPropertyIndex, 'name']) || '当前关系'}`}
          open={relationPropertyIndex !== null}
          forceRender
          width={640}
          onOk={saveRelationProperties}
          onCancel={() => setRelationPropertyIndex(null)}
          okText="确定"
          cancelText="取消"
        >
          <Form form={relationPropertyForm} layout="vertical">
            <RelationPropertyEditor />
          </Form>
        </Modal>
      </Modal>

      {/* 添加节点属性：多选现有定义，或输入新名称 */}
      <Modal
        title="添加节点属性"
        open={addPropOpen}
        onOk={handleAddProperties}
        onCancel={() => {
          setAddPropOpen(false);
          setAddPropValues([]);
        }}
        okText="添加"
        destroyOnClose
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          可多选已有属性，也可直接输入新属性名称后回车。选中已有属性会自动回填编码和类型；
          新属性的编码留空，添加后在列表里补齐即可。
        </Typography.Paragraph>
        <Select
          mode="tags"
          style={{ width: '100%' }}
          value={addPropValues}
          onChange={(values) => setAddPropValues(values as string[])}
          options={propertyLibrary.map((item) => ({
            value: item.key,
            label: `${item.name}（${item.code || '无编码'}）`,
          }))}
          placeholder="选择已有属性，或输入新属性名称"
          tokenSeparators={[',', '，']}
          optionFilterProp="label"
        />
      </Modal>

      {/* 添加节点关系：选择要关联的目标节点类型 */}
      <Modal
        title="添加节点关系"
        open={addRelOpen}
        onOk={handleAddRelations}
        onCancel={() => {
          setAddRelOpen(false);
          setAddRelTargets([]);
        }}
        okText="添加"
        destroyOnClose
      >
        <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
          选择要关联的节点类型（可多选）。关系名称默认取目标类名，编码按
          「当前类_HAS_目标类」生成，排序自动接在末尾；添加后仍可在表格里改名/改编码。
          已有该目标类型关系的关系会自动跳过。
        </Typography.Paragraph>
        <Select
          mode="multiple"
          style={{ width: '100%' }}
          value={addRelTargets}
          onChange={(values) => setAddRelTargets(values as string[])}
          options={classOptions}
          placeholder="选择目标节点类型，如 Symptom / Drug / Check"
          optionFilterProp="label"
          allowClear
        />
      </Modal>
    </Row>
  );
}
