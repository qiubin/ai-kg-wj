import { PlusOutlined, EditOutlined, DeleteOutlined, EyeOutlined, ArrowLeftOutlined } from '@ant-design/icons';
import { Button, Col, Empty, Input, InputNumber, Row, Space, Typography, message, Modal, Form, Select, Collapse, Divider, Table, Tag } from 'antd';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { listKnowledgeTemplates, saveKnowledgeTemplate, updateKnowledgeTemplate, deleteKnowledgeTemplate, listTemplateGroups, createTemplateGroup, updateTemplateGroup, type GraphTemplateGroup } from '../../api/knowledge';
import { ModelList } from './ModelList';
import { PackList } from './PackList';
import { DICT_SOURCES } from '../settings/DictManager';
import { getPromptConfigs } from '../../api/prompts';
import { defaultTemplateGroup, graphTemplateGroup, GRAPH_TEMPLATE_GROUPS } from '../../utils/graphTemplateGroups';
import { readRelationProperties, type RelationPropertyDefinition } from '../../utils/graphRelationProperties';
import { tableDetailColumn } from '../../components/TableDetails';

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
  // 模板结构默认列表维护，echarts 降为可选预览（复杂模板力导向图不可读）。
  const [previewOpen, setPreviewOpen] = useState(false);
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
      if (selectId) {
        // 编辑保存后回选该模型；初始加载停在列表态（模型扁平列表为主页）。
        setSelectedTemplate(data.find(t => t.id === selectId) || null);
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

  // 编辑对象显式传入（外层列表行操作），不再依赖 activeGroup。
  const [editingGroupId, setEditingGroupId] = useState('');
  const openGroupModal = (mode: 'add' | 'edit', groupId?: string) => {
    const target = groups.find(g => g.id === groupId);
    setEditingGroupId(groupId || '');
    groupForm.setFieldsValue({
      name: mode === 'edit' ? target?.name : '',
      description: mode === 'edit' ? target?.description : '',
      dict_sources: mode === 'edit' ? target?.dict_sources : [],
    });
    setGroupModalMode(mode);
  };

  /** 选中源 → category 并集；编辑时保留源外本地域（exam_basis）。 */
  const deriveCategories = (sources: string[], previous: string[]): string[] => {
    const fromSources = new Set(DICT_SOURCES.filter(d => sources.includes(d.code)).map(d => d.category));
    const preserved = previous.filter(c => !DICT_SOURCES.some(d => d.category === c));
    return [...new Set([...fromSources, ...preserved])];
  };

  const handleGroupSave = async () => {
    try {
      const values = await groupForm.validateFields();
      setGroupSaving(true);
      if (groupModalMode === 'edit' && editingGroupId) {
        const current = groups.find(g => g.id === editingGroupId);
        const saved = await updateTemplateGroup(editingGroupId, {
          name: String(values.name).trim(),
          categories: deriveCategories(values.dict_sources || [], current?.categories || []),
          dict_sources: values.dict_sources || [],
          default_template_id: current?.default_template_id || '',
          description: String(values.description || '').trim(),
        });
        setGroups(previous => previous.map(g => (g.id === saved.id ? saved : g)));
        message.success('知识模板已修改');
      } else {
        const saved = await createTemplateGroup(String(values.name).trim(), {
          dict_sources: values.dict_sources || [],
          categories: deriveCategories(values.dict_sources || [], []),
          description: String(values.description || '').trim(),
        });
        setGroups(previous => [...previous, saved]);
        message.success('知识模板已新增，请进入「图谱模型」新建或调整模型');
      }
      setGroupModalMode(null);
    } catch (error: any) {
      if (!error?.errorFields) message.error(error?.response?.data?.detail || '保存失败，请重试');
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
  }, [selectedTemplate, pageModel, previewOpen]);

  // ── 三态视图：知识模板列表 → 该模板的图谱模型列表 → 模型结构详情 ──
  const [activeTypeId, setActiveTypeId] = useState('');
  const [savingDefault, setSavingDefault] = useState(false);

  const handleSetDefault = async (template: any) => {
    const typeId = templateGroup(template);
    const group = groups.find(g => g.id === typeId);
    if (!group) { message.error('模型类型未知，无法设置默认'); return; }
    setSavingDefault(true);
    try {
      const saved = await updateTemplateGroup(typeId, {
        categories: group.categories,
        dict_sources: group.dict_sources,
        default_template_id: template.id,
        description: group.description,
      });
      setGroups(prev => prev.map(g => (g.id === saved.id ? saved : g)));
      message.success(`「${stripModelSuffix(template.name)}」已设为该类型的默认抽取模型`);
    } catch {
      message.error('设置默认失败');
    } finally {
      setSavingDefault(false);
    }
  };


  // 编辑弹窗集合：列表态与详情态共用（提前 return 前定义为变量）。
  const modals = (
    <>
      <Modal title={groupModalMode === 'edit' ? '修改知识模板' : '新增知识模板'} open={groupModalMode !== null}
        onOk={handleGroupSave} onCancel={() => setGroupModalMode(null)} confirmLoading={groupSaving}
        okText="保存" cancelText="取消">
        <Form form={groupForm} layout="vertical">
          <Form.Item name="name" label="名称" rules={[{ required: true, whitespace: true, message: '请输入名称' }, { max: 40, message: '最多 40 个字符' }]}>
            <Input maxLength={40} placeholder="如：疾病、中医、康复" />
          </Form.Item>
          <Form.Item name="dict_sources" label="字典知识数据源（决定抽取挂码的字典域）">
            <Select
              mode="multiple"
              options={DICT_SOURCES.map(d => ({ value: d.code, label: d.label }))}
              placeholder="选择该知识模板绑定的业务库字典源"
              allowClear
              optionFilterProp="label"
            />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input maxLength={200} placeholder="可选" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Basic Edit Modal */}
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
    </>
  );

  if (!selectedTemplate && !activeTypeId) {
    return (
      <div style={{ background: '#fff', margin: -16, padding: 16, minHeight: '100vh' }}>
        <PackList
          groups={groups}
          templates={templates}
          loading={loading}
          onChanged={fetchTemplates}
          onManage={(typeId) => setActiveTypeId(typeId)}
          onAdd={() => openGroupModal('add')}
          onEdit={(typeId) => openGroupModal('edit', typeId)}
        />
        {modals}
      </div>
    );
  }

  if (!selectedTemplate) {
    const packType = groups.find(g => g.id === activeTypeId);
    const packTemplates = templates.filter(t => templateGroup(t) === activeTypeId || t.payload.management_group === activeTypeId);
    return (
      <div style={{ background: '#fff', margin: -16, padding: 16, minHeight: '100vh' }}>
        <ModelList
          packName={packType?.name || ''}
          onBack={() => setActiveTypeId('')}
          templates={templates}
          groups={groups}
          savingDefault={savingDefault}
          onOpen={(t) => setSelectedTemplate(t)}
          onAdd={openBasicAdd}
          onEdit={(t) => { setSelectedTemplate(t); openBasicEdit(); }}
          onDelete={(t) => { setSelectedTemplate(t); handleDeleteTemplate(); }}
          onSetDefault={handleSetDefault}
        />
        {modals}
      </div>
    );
  }

  return (
    <div style={{ background: '#fff', margin: -16, padding: 16, minHeight: '100vh' }}>
      <div style={{ background: '#fff', borderRadius: 8, boxShadow: '0 2px 8px rgba(0,0,0,0.05)', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <div style={{ padding: '12px 16px', borderBottom: '1px solid #f0f0f0' }}>
          <Space>
            <Button size="small" icon={<ArrowLeftOutlined />} onClick={() => setSelectedTemplate(null)}>返回模型列表</Button>
            <Typography.Text type="secondary">
              图谱知识模板 / {templateGroup(selectedTemplate) === 'tcm' ? '中医' : templateGroup(selectedTemplate) === 'shared' ? '公共' : '疾病'}
            </Typography.Text>
          </Space>
        </div>
        <div>
          <div style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <Space>
                <Typography.Title level={5} style={{ margin: 0 }}>{stripModelSuffix(selectedTemplate.name)}</Typography.Title>
                <Tag bordered={false} color="blue">{pageModel?.code}</Tag>
                <Typography.Text type="secondary">{pageModel?.parentName || '根类'}</Typography.Text>
              </Space>
              <Space>
                <Button icon={<EyeOutlined />} onClick={() => setPreviewOpen(v => !v)}>
                  {previewOpen ? '收起图形' : '图形预览'}
                </Button>
                <Button icon={<EditOutlined />} onClick={openFullNodeEditor}>编辑模型与关系</Button>
              </Space>
            </div>
              {previewOpen && (
                <div ref={chartRef} style={{ height: 380, background: '#fafafa', borderRadius: 8, marginBottom: 16 }} />
              )}
              <Typography.Text strong>节点类</Typography.Text>
              <Table
                size="small" rowKey="code" style={{ margin: '8px 0 16px' }} pagination={false}
                columns={[
                  { title: '类编码', dataIndex: 'code', width: 160 },
                  { title: '类名', dataIndex: 'name' },
                  { title: '属性数', width: 80, render: (_: unknown, r: PageModel) => r.properties.length },
                  { title: '上级类', dataIndex: 'parentName', width: 140, render: (v: string) => v || '—' },
                  tableDetailColumn<PageModel>({
                    label: '属性',
                    title: row => '节点类属性 · ' + row.name,
                    available: row => row.properties.length > 0,
                    content: row => (
                      <Space wrap size={[8, 4]}>
                        {row.properties.map(p => (
                          <Tag key={p.code} bordered={false}>{p.name}（{p.code}）</Tag>
                        ))}
                      </Space>
                    ),
                  }),
                ]}
                dataSource={pageModel ? [pageModel] : []}
              />
              <Typography.Text strong>关系（起点均为本类）</Typography.Text>
              <Table
                size="small" rowKey="code" style={{ marginTop: 8 }} pagination={{ pageSize: 10, showSizeChanger: false }}
                columns={[
                  { title: '关系名', dataIndex: 'name' },
                  { title: '编码', dataIndex: 'code', width: 200 },
                  { title: '目标类', dataIndex: 'targetClassCode', width: 160 },
                  { title: '关系属性', width: 90, render: (_: unknown, r: PropertyItem) => r.rel_properties?.length || '—' },
                  tableDetailColumn<PropertyItem>({
                    label: '属性',
                    title: row => '关系属性 · ' + row.name,
                    available: row => Boolean(row.rel_properties?.length),
                    content: row => (
                      <Space wrap size={[8, 4]}>
                        {row.rel_properties?.map((p, i) => (
                          <Tag key={i} bordered={false}>{p.name}（{p.code}）</Tag>
                        ))}
                      </Space>
                    ),
                  }),
                ]}
                dataSource={(pageModel?.relations || []).map(r => ({ ...r, key: r.code }))}
              />
            </div>
          </div>
        </div>
        {modals}
      </div>
  );
}
