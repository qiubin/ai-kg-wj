import { Form, message, Modal } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { listKnowledgeTemplates, saveKnowledgeTemplate, updateKnowledgeTemplate, deleteKnowledgeTemplate, listTemplateGroups, createTemplateGroup, updateTemplateGroup, type GraphTemplateGroup } from '../../api/knowledge';
import { ModelList } from './ModelList';
import { PackList } from './PackList';
import { DICT_SOURCES } from '../settings/DictManager';
import { getPromptConfigs } from '../../api/prompts';
import { defaultTemplateGroup, graphTemplateGroup, GRAPH_TEMPLATE_GROUPS } from '../../utils/graphTemplateGroups';
import { readRelationProperties } from '../../utils/graphRelationProperties';
import {
  EMPTY_MODEL,
  stripModelSuffix,
  nodeClassMeta,
  normalizeOrder,
  toPageModel,
  toPayload,
  withoutDisplay,
  type PageModel,
  type PropertyDef,
  type PropertyItem,
} from './graphTemplates/modelUtils';
import {
  applyTouchedLists,
  buildClassOptions,
  buildPropertyLibrary,
  buildPromptConfig,
  duplicateMessage,
  findBadTarget,
  mergeSelectedProperties,
  mergeSelectedRelations,
  reportSaveError,
} from './graphTemplates/saveHelpers';
import { GroupModal } from './graphTemplates/GroupModal';
import { BasicInfoModal } from './graphTemplates/BasicInfoModal';
import { ItemModal, type EditingItem } from './graphTemplates/ItemModal';
import { AddPropertyModal, AddRelationModal } from './graphTemplates/AddItemModals';
import { TemplateDetailView } from './graphTemplates/TemplateDetailView';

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
  const [editingItem, setEditingItem] = useState<EditingItem>(null);
  const [relationPropertyForm] = Form.useForm();
  const [relationPropertyIndex, setRelationPropertyIndex] = useState<number | null>(null);

  // 代码内置的默认提示词：用于预填输入框与「恢复默认」——空文本框+截断示例
  // 是"不知道怎么配置"的根因。
  const [promptDefaults, setPromptDefaults] = useState<Record<string, string>>({});

  const pageModel = useMemo<PageModel | null>(() => {
    if (!selectedTemplate) return null;
    return toPageModel(selectedTemplate.payload || {});
  }, [selectedTemplate]);

  // ── 现有定义库：全部图谱模板的属性并集 ──
  const propertyLibrary = useMemo<PropertyDef[]>(() => buildPropertyLibrary(templates), [templates]);

  const classOptions = useMemo(() => buildClassOptions(templates), [templates]);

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
    const { list: nextList, skipped } = mergeSelectedProperties(current, addPropValues, propertyLibrary);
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
    const { list: nextList, skipped } = mergeSelectedRelations(
      current,
      addRelTargets,
      classOptions,
      String(pageModel?.code || '').trim(),
    );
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
        model.code = values.code;
        model.name = stripModelSuffix(values.name);
        applyTouchedLists(values, itemForm, model);

        // 保存前校验：编码/名称不重复；目标类型必须能在某个模板里找到。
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
        const badTarget = findBadTarget(model.relations, classCodes);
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
          const promptConfig = buildPromptConfig(values, promptDefaults);
          if (promptConfig) {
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
      reportSaveError(error);
    }
  };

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
      <GroupModal
        groupModalMode={groupModalMode}
        groupForm={groupForm}
        groupSaving={groupSaving}
        onOk={handleGroupSave}
        onCancel={() => setGroupModalMode(null)}
      />

      {/* Basic Edit Modal */}
      <BasicInfoModal
        basicMode={basicMode}
        open={isBasicModalOpen}
        basicForm={basicForm}
        groupOptions={groupOptions}
        onOk={handleBasicOk}
        onCancel={() => setIsBasicModalOpen(false)}
      />

      {/* Full Item Modal */}
      <ItemModal
        editingItem={editingItem}
        open={isItemModalOpen}
        itemForm={itemForm}
        classOptions={classOptions}
        promptDefaults={promptDefaults}
        relationPropertyForm={relationPropertyForm}
        relationPropertyIndex={relationPropertyIndex}
        onOk={handleItemOk}
        onCancel={() => setIsItemModalOpen(false)}
        onOpenAddProperty={openAddProperty}
        onOpenAddRelation={openAddRelation}
        onOpenRelationProperties={openRelationProperties}
        onSaveRelationProperties={saveRelationProperties}
        onCloseRelationProperties={() => setRelationPropertyIndex(null)}
      />

      {/* 添加节点属性：多选现有定义，或输入新名称 */}
      <AddPropertyModal
        open={addPropOpen}
        values={addPropValues}
        propertyLibrary={propertyLibrary}
        onChange={(values) => setAddPropValues(values as string[])}
        onOk={handleAddProperties}
        onCancel={() => {
          setAddPropOpen(false);
          setAddPropValues([]);
        }}
      />

      {/* 添加节点关系：选择要关联的目标节点类型 */}
      <AddRelationModal
        open={addRelOpen}
        targets={addRelTargets}
        classOptions={classOptions}
        onChange={(values) => setAddRelTargets(values as string[])}
        onOk={handleAddRelations}
        onCancel={() => {
          setAddRelOpen(false);
          setAddRelTargets([]);
        }}
      />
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
    <>
      <TemplateDetailView
        selectedTemplate={selectedTemplate}
        pageModel={pageModel}
        groupBreadcrumb={templateGroup(selectedTemplate) === 'tcm' ? '中医' : templateGroup(selectedTemplate) === 'shared' ? '公共' : '疾病'}
        previewOpen={previewOpen}
        onTogglePreview={() => setPreviewOpen(v => !v)}
        onBack={() => setSelectedTemplate(null)}
        onEditFullNode={openFullNodeEditor}
        onEditItem={openPropOrRelEditor}
      />
      {modals}
    </>
  );
}
