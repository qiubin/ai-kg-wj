import LayeredSchema from './graphTemplates/LayeredSchema';
import { QueryBar, useQueryDraft } from '../../components/QueryBar';
import {
  ArrowLeftOutlined,
  DatabaseOutlined,
  PlusOutlined,
  ReloadOutlined,
  SettingOutlined,
  StarFilled,
} from '@ant-design/icons';
import {
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Space,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { SeqTable } from '../../components/SeqTable';
import {
  createTemplateGroup,
  deleteKnowledgeTemplate,
  deleteTemplateGroup,
  getTemplateGroupReadiness,
  listDictBindings,
  listKnowledgeTemplates,
  listTemplateGroups,
  saveKnowledgeTemplate,
  updateKnowledgeTemplate,
  updateTemplateGroup,
  type DictBindingRow,
  type DictSourceMeta,
  type GraphTemplateGroup,
  type KnowledgeTemplate,
  type PackReadiness,
} from '../../api/knowledge';
import { getPromptConfigs } from '../../api/prompts';
import { readRelationProperties } from '../../utils/graphRelationProperties';
import { defaultTemplateGroup, graphTemplateGroup, GRAPH_TEMPLATE_GROUPS } from '../../utils/graphTemplateGroups';
import { DICT_SOURCES, DictManager } from '../settings/DictManager';
import { AddPropertyModal, AddRelationModal } from './graphTemplates/AddItemModals';
import { BasicInfoModal } from './graphTemplates/BasicInfoModal';
import { GroupModal } from './graphTemplates/GroupModal';
import { ItemModal, type EditingItem } from './graphTemplates/ItemModal';
import {
  countModelRelations,
  EMPTY_MODEL,
  nodeClassMeta,
  normalizeOrder,
  sortTemplates,
  stripModelSuffix,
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
  buildPromptConfig,
  buildPropertyLibrary,
  duplicateMessage,
  findBadTarget,
  mergeSelectedProperties,
  mergeSelectedRelations,
  reportSaveError,
} from './graphTemplates/saveHelpers';
import { TemplateDetailView } from './graphTemplates/TemplateDetailView';

const groupLabel = (name: string) => name.replace(/知识标准模板|知识模板/g, '图谱');
const modelRelationsHint = '关联实体类型按直接关系的目标实体类型去重，关系按实体类型中定义的条数统计';

function countDictTerms(readiness: PackReadiness) {
  return readiness.categories.reduce((total, category) => total + category.rows, 0);
}

/**
 * 图谱模板：经典三层全宽下钻列表（无 Tab、无次级左侧栏）
 * 第 1 层：图谱分组列表（西医-疾病图谱分组 / 中医-图谱分组 …，自动隐藏空「公共」分组）
 * 第 2 层：该图谱分组下的实体类型列表
 * 第 3 层：模型结构与抽取闭包详情
 */
export function GraphTemplates() {
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [params] = useSearchParams();
  const [groups, setGroups] = useState<GraphTemplateGroup[]>(GRAPH_TEMPLATE_GROUPS);
  const [dictBindings, setDictBindings] = useState<DictBindingRow[]>([]);
  const [dictSources, setDictSources] = useState<DictSourceMeta[]>([]);
  const [categoryLabels, setCategoryLabels] = useState<Record<string, string>>({});
  const [packReadiness, setPackReadiness] = useState<Record<string, PackReadiness>>({});
  const [loading, setLoading] = useState(false);

  // 三层下钻状态：空 = 第 1 层图谱分组列表；有 activePackId = 第 2 层模型列表；有 selectedTemplate = 第 3 层详情
  const [activePackId, setActivePackId] = useState<string>('');
  const [selectedTemplate, setSelectedTemplate] = useState<KnowledgeTemplate | null>(null);
  const [packQuery, setPackQuery] = useState('');
  const [modelQuery, setModelQuery] = useState('');
  const [modelPage, setModelPage] = useState(1);
  const [packPage, setPackPage] = useState(1);
  const packsSearch = useQueryDraft({ text: packQuery }, { text: '' }, next => {
    setPackQuery(next.text);
    setPackPage(1);
  });
  const modelsSearch = useQueryDraft({ text: modelQuery }, { text: '' }, next => {
    setModelQuery(next.text);
    setModelPage(1);
  });
  const [previewOpen, setPreviewOpen] = useState(false);
  const [dictPack, setDictPack] = useState<GraphTemplateGroup | null>(null);

  // 图谱分组配置弹窗
  const [groupModalMode, setGroupModalMode] = useState<'add' | 'edit' | null>(null);
  const [editingGroupId, setEditingGroupId] = useState('');
  const [groupSaving, setGroupSaving] = useState(false);
  const [groupForm] = Form.useForm();
  const [savingDefault, setSavingDefault] = useState(false);

  // 模型基本信息弹窗
  const [isBasicModalOpen, setIsBasicModalOpen] = useState(false);
  const [basicMode, setBasicMode] = useState<'add' | 'edit'>('add');
  const [editingBasicTemplate, setEditingBasicTemplate] = useState<KnowledgeTemplate | null>(null);
  const [basicForm] = Form.useForm();

  // 模型结构 / 单属性 / 单关系编辑弹窗
  const [isItemModalOpen, setIsItemModalOpen] = useState(false);
  const [itemForm] = Form.useForm();
  const [editingItem, setEditingItem] = useState<EditingItem>(null);
  const [relationPropertyForm] = Form.useForm();
  const [relationPropertyIndex, setRelationPropertyIndex] = useState<number | null>(null);
  const [promptDefaults, setPromptDefaults] = useState<Record<string, string>>({});

  // 添加属性/关系弹窗
  const [addPropOpen, setAddPropOpen] = useState(false);
  const [addPropValues, setAddPropValues] = useState<string[]>([]);
  const [addRelOpen, setAddRelOpen] = useState(false);
  const [addRelTargets, setAddRelTargets] = useState<string[]>([]);

  const groupNameMap = useMemo(() => Object.fromEntries(groups.map((g) => [g.id, groupLabel(g.name)])), [groups]);
  const dictBindingMap = useMemo(
    () => Object.fromEntries(dictBindings.map((b) => [b.class_code, b])),
    [dictBindings],
  );
  const templateById = useMemo(
    () => Object.fromEntries(templates.map((t) => [t.id, t])),
    [templates],
  );

  const templateGroup = useCallback(
    (template: KnowledgeTemplate) => graphTemplateGroup(template, groups),
    [groups],
  );

  const groupCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const t of templates) {
      const gid = templateGroup(t);
      counts[gid] = (counts[gid] || 0) + 1;
    }
    return counts;
  }, [templates, templateGroup]);

  // 隐藏无模型的空「公共」分组；编辑模型归属下拉同样隐藏空「公共」
  const visiblePacks = useMemo(
    () => groups.filter((g) => !(g.id === 'shared' && (groupCounts[g.id] ?? 0) === 0)),
    [groups, groupCounts],
  );
  const groupOptions = useMemo(
    () => visiblePacks.map((g) => ({ value: g.id, label: groupLabel(g.name) })),
    [visiblePacks],
  );

  const activePack = useMemo(
    () => (activePackId ? groups.find((g) => g.id === activePackId) || null : null),
    [activePackId, groups],
  );

  const pageModel = useMemo<PageModel | null>(() => {
    if (!selectedTemplate) return null;
    return toPageModel(selectedTemplate.payload || {});
  }, [selectedTemplate]);

  const propertyLibrary = useMemo<PropertyDef[]>(() => buildPropertyLibrary(templates), [templates]);
  const classOptions = useMemo(() => buildClassOptions(templates), [templates]);

  const loadPackReadiness = useCallback((groupList: GraphTemplateGroup[]) => {
    groupList
      .filter((g) => g.id !== 'shared')
      .forEach((g) => {
        getTemplateGroupReadiness(g.id)
          .then((r) => setPackReadiness((prev) => ({ ...prev, [g.id]: r })))
          .catch(() => {});
      });
  }, []);

  const fetchAll = useCallback(async (selectId?: string) => {
    setLoading(true);
    try {
      const [tplList, groupList, bindingsPayload] = await Promise.all([
        listKnowledgeTemplates('graph'),
        listTemplateGroups(),
        listDictBindings().catch(() => null),
      ]);
      setTemplates(tplList);
      setGroups(groupList);
      loadPackReadiness(groupList);
      if (bindingsPayload) {
        setDictBindings(bindingsPayload.bindings || []);
        setDictSources(bindingsPayload.options?.sources || []);
        setCategoryLabels(bindingsPayload.options?.category_labels || {});
      }
      if (selectId) {
        setSelectedTemplate(tplList.find((t) => t.id === selectId) || null);
      } else {
        setSelectedTemplate((prev) => (prev ? tplList.find((t) => t.id === prev.id) || null : null));
      }
    } catch {
      message.error('加载图谱模板失败');
    } finally {
      setLoading(false);
    }
  }, [loadPackReadiness]);

  useEffect(() => {
    void fetchAll();
    getPromptConfigs()
      .then((res) => setPromptDefaults(res.defaults || {}))
      .catch(() => {});
  }, [fetchAll]);

  // 当前包如果被删，退回第 1 层
  useEffect(() => {
    if (activePackId && !groups.some((g) => g.id === activePackId)) {
      setActivePackId('');
    }
  }, [activePackId, groups]);

  const filteredPacks = useMemo(() => {
    const q = packQuery.trim().toLowerCase();
    if (!q) return visiblePacks;
    return visiblePacks.filter(
      (g) => (g.name + groupLabel(g.name)).toLowerCase().includes(q) || (g.description || '').toLowerCase().includes(q),
    );
  }, [visiblePacks, packQuery]);

  const entityNames = useMemo(() => new Map(templates.map(t =>
    [toPageModel(t.payload).code, stripModelSuffix(t.name)] as const)), [templates]);

  const packModelRows = useMemo(() => {
    if (!activePackId) return [];
    const q = modelQuery.trim().toLowerCase();
    return sortTemplates(templates)
      .filter((t) => templateGroup(t) === activePackId)
      .map((t) => {
        const model = toPageModel(t.payload);
        return {
          key: t.id,
          template: t,
          name: stripModelSuffix(t.name),
          code: model.code,
          remark: model.remark,
          propertyCount: model.properties.length,
          ...countModelRelations(model.relations),
          isDefault: Boolean(activePack && activePack.default_template_id === t.id),
          binding: model.code ? dictBindingMap[model.code] : undefined,
        };
      })
      .filter((r) => !q || `${r.name} ${r.code} ${r.remark}`.toLowerCase().includes(q));
  }, [activePackId, activePack, templates, templateGroup, dictBindingMap, modelQuery]);

  const nextTemplateOrder = () => {
    const max = templates.reduce((value, template) => Math.max(value, nodeClassMeta(template).order), 0);
    return max > 0 ? max + 10 : 1000;
  };

  // ── 图谱分组（包）操作 ──────────────────────────────────────────────────

  const openGroupModal = (mode: 'add' | 'edit', groupId?: string) => {
    const target = groups.find((g) => g.id === groupId);
    setEditingGroupId(groupId || '');
    groupForm.resetFields();
    groupForm.setFieldsValue({
      name: mode === 'edit' ? target?.name : '',
      default_template_id: mode === 'edit' ? (target?.default_template_id || undefined) : undefined,
      dict_sources: mode === 'edit' ? (target?.dict_sources || []) : [],
      enabled_rule_categories: mode === 'edit' ? (target?.enabled_rule_categories || []) : [],
      include_exam_basis: mode === 'edit' ? Boolean(target?.categories?.includes('exam_basis')) : false,
      description: mode === 'edit' ? (target?.description || '') : '',
    });
    setGroupModalMode(mode);
  };

  const deriveCategories = (sources: string[], includeExamBasis: boolean, previous: string[]): string[] => {
    const catalog = dictSources.length
      ? dictSources.map((s) => ({ code: s.code, category: s.category }))
      : DICT_SOURCES.map((s) => ({ code: s.code, category: s.category }));
    const fromSources = catalog.filter((d) => sources.includes(d.code)).map((d) => d.category);
    const knownSourceCats = new Set(catalog.map((d) => d.category));
    const preservedCustom = previous.filter((c) => !knownSourceCats.has(c) && c !== 'exam_basis');
    const result = new Set([...fromSources, ...preservedCustom]);
    if (includeExamBasis) result.add('exam_basis');
    return [...result];
  };

  const handleGroupSave = async () => {
    try {
      const values = await groupForm.validateFields();
      setGroupSaving(true);
      const selectedSources: string[] = values.dict_sources || [];
      const includeExamBasis = Boolean(values.include_exam_basis);
      if (groupModalMode === 'edit' && editingGroupId) {
        const current = groups.find((g) => g.id === editingGroupId);
        const saved = await updateTemplateGroup(editingGroupId, {
          name: String(values.name).trim(),
          categories: deriveCategories(selectedSources, includeExamBasis, current?.categories || []),
          dict_sources: selectedSources,
          enabled_rule_categories: values.enabled_rule_categories || [],
          default_template_id: values.default_template_id || '',
          description: String(values.description || '').trim(),
        });
        setGroups((prev) => prev.map((g) => (g.id === saved.id ? saved : g)));
        loadPackReadiness([saved]);
        message.success('图谱分组配置已保存');
      } else {
        const saved = await createTemplateGroup(String(values.name).trim(), {
          dict_sources: selectedSources,
          enabled_rule_categories: values.enabled_rule_categories || [],
          categories: deriveCategories(selectedSources, includeExamBasis, []),
          default_template_id: values.default_template_id || '',
          description: String(values.description || '').trim(),
        });
        setGroups((prev) => [...prev, saved]);
        loadPackReadiness([saved]);
        message.success(`已新建图谱分组「${saved.name}」`);
      }
      setGroupModalMode(null);
    } catch (error: any) {
      if (!error?.errorFields) message.error(error?.response?.data?.detail || '保存失败，请重试');
    } finally {
      setGroupSaving(false);
    }
  };

  const handleDeleteGroup = async (group: GraphTemplateGroup) => {
    try {
      await deleteTemplateGroup(group.id);
      message.success(`已删除图谱分组「${group.name}」`);
      if (activePackId === group.id) setActivePackId('');
      await fetchAll();
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '删除失败');
    }
  };

  const handleSetDefault = async (template: KnowledgeTemplate, targetPackId: string) => {
    const group = groups.find((g) => g.id === targetPackId);
    if (!group) return;
    setSavingDefault(true);
    try {
      const saved = await updateTemplateGroup(targetPackId, {
        default_template_id: template.id,
      });
      setGroups((prev) => prev.map((g) => (g.id === saved.id ? saved : g)));
      message.success(`已将「${stripModelSuffix(template.name)}」设为默认起始实体`);
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '设置默认失败');
    } finally {
      setSavingDefault(false);
    }
  };

  // ── 模型 CRUD ───────────────────────────────────────────────────────────

  const openBasicAdd = () => {
    setBasicMode('add');
    setEditingBasicTemplate(null);
    basicForm.resetFields();
    basicForm.setFieldsValue({
      order: nextTemplateOrder(),
      remark: '',
      management_group: activePackId ? defaultTemplateGroup(activePackId, groups) : defaultTemplateGroup('disease', groups),
    });
    setIsBasicModalOpen(true);
  };

  const openBasicEdit = (target: KnowledgeTemplate) => {
    const meta = nodeClassMeta(target);
    const model = toPageModel(target.payload || {});
    setBasicMode('edit');
    setEditingBasicTemplate(target);
    basicForm.resetFields();
    basicForm.setFieldsValue({
      name: stripModelSuffix(target.name),
      code: model.code || '',
      order: meta.order || undefined,
      remark: meta.remark,
      management_group: templateGroup(target),
    });
    setIsBasicModalOpen(true);
  };

  const handleBasicOk = async () => {
    try {
      const values = await basicForm.validateFields();
      const remark = String(values.remark ?? '').trim();
      if (basicMode === 'add') {
        const order = normalizeOrder(values.order, nextTemplateOrder());
        const payload = {
          management_group: values.management_group,
          node_classes: [{
            classCode: String(values.code).trim(),
            className: stripModelSuffix(values.name),
            order,
            ...(remark ? { remark } : {}),
            parentClassCode: 'NODE',
            parentClassName: '图谱节点标签',
            properties: [],
          }],
          relation_templates: [],
        };
        const created = await saveKnowledgeTemplate(stripModelSuffix(values.name), 'graph', payload);
        message.success('已新增实体类型');
        setIsBasicModalOpen(false);
        await fetchAll(created.id);
      } else if (editingBasicTemplate) {
        const currentModel = toPageModel(editingBasicTemplate.payload || {});
        const order = normalizeOrder(values.order, currentModel.order || 0);
        const payload = toPayload(editingBasicTemplate.payload || {}, {
          ...currentModel,
          code: String(values.code).trim(),
          name: stripModelSuffix(values.name),
          order,
          remark,
        });
        payload.management_group = values.management_group;
        await updateKnowledgeTemplate(editingBasicTemplate.id, stripModelSuffix(values.name), 'graph', payload);
        message.success('基本信息已更新');
        setIsBasicModalOpen(false);
        const keepSelected = selectedTemplate?.id === editingBasicTemplate.id ? editingBasicTemplate.id : undefined;
        await fetchAll(keepSelected);
      }
    } catch (error: any) {
      if (!error?.errorFields) message.error(error?.response?.data?.detail || '保存失败，请重试');
    }
  };

  const handleDeleteTemplate = async (target: KnowledgeTemplate) => {
    try {
      await deleteKnowledgeTemplate(target.id);
      message.success(`已删除「${stripModelSuffix(target.name)}」`);
      if (selectedTemplate?.id === target.id) setSelectedTemplate(null);
      await fetchAll();
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '删除失败');
    }
  };

  // ── 结构 / 属性 / 关系编辑 ──────────────────────────────────────────────

  const openFullNodeEditor = () => {
    if (!selectedTemplate) return;
    const payload = (selectedTemplate.payload || {}) as any;
    const model = pageModel || EMPTY_MODEL;
    const promptConfig = payload.prompt_config || {};
    setEditingItem({ type: 'full_node' });
    itemForm.resetFields();
    itemForm.setFieldsValue({
      name: stripModelSuffix(selectedTemplate.name),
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
    const prop = (propType === 'relation' ? model.relations : model.properties)[idx];
    if (!prop) return;
    setEditingItem({ type: propType, index: idx });
    itemForm.resetFields();
    itemForm.setFieldsValue(
      propType === 'relation'
        ? { ...prop, rel_properties: prop.rel_properties || [] }
        : { ...prop, required: prop.required !== false },
    );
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

  const handleAddProperties = () => {
    const current = (itemForm.getFieldValue('node_properties') || []) as PropertyItem[];
    const { list: nextList, skipped } = mergeSelectedProperties(current, addPropValues, propertyLibrary);
    if (nextList.length === current.length) {
      message.warning('没有可添加的属性：名称或编码已存在');
      return;
    }
    itemForm.setFieldValue('node_properties', nextList);
    message.success(`已添加 ${nextList.length - current.length} 个属性` + (skipped ? `，跳过 ${skipped} 个重复项` : ''));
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
      message.warning('没有可添加的关系：所选目标实体类型已存在关系');
      return;
    }
    itemForm.setFieldValue('node_relations', nextList);
    message.success(`已添加 ${nextList.length - current.length} 条关系` + (skipped ? `，跳过 ${skipped} 个已存在目标实体类型` : ''));
    setAddRelOpen(false);
    setAddRelTargets([]);
  };

  const handleItemOk = async () => {
    if (!selectedTemplate) return;
    try {
      const values = await itemForm.validateFields();
      const currentPayload = selectedTemplate.payload || {};
      const model = toPageModel(currentPayload);
      let payloadToSave: any = currentPayload;
      let templateNameToSave = selectedTemplate.name;

      if (editingItem?.type === 'full_node') {
        templateNameToSave = stripModelSuffix(values.name);
        model.code = String(values.code).trim();
        model.name = stripModelSuffix(values.name);
        applyTouchedLists(values, itemForm, model);

        const propertyError = duplicateMessage(model.properties, '属性');
        if (propertyError) { message.error(propertyError); return; }
        const relationError = duplicateMessage(model.relations, '关系');
        if (relationError) { message.error(relationError); return; }
        const classCodes = new Set(classOptions.map((option) => option.value));
        const badTarget = findBadTarget(model.relations, classCodes);
        if (badTarget) {
          message.error(`目标实体类型不存在：${badTarget.targetClassCode}（请先在某个模板里定义该实体类型）`);
          return;
        }
        payloadToSave = toPayload(currentPayload, model, true);
        const promptTouched =
          values.prompt_system !== undefined ||
          values.prompt_instruction !== undefined ||
          Array.isArray(values.few_shot_examples);
        if (promptTouched) {
          const promptConfig = buildPromptConfig(values, promptDefaults);
          if (promptConfig) payloadToSave.prompt_config = promptConfig;
          else delete payloadToSave.prompt_config;
        }
      } else if ((editingItem?.type === 'property' || editingItem?.type === 'relation') && editingItem.index !== undefined) {
        if (editingItem.type === 'relation') {
          const target = String(values.targetClassCode || '').trim();
          if (target && !classOptions.some((option) => option.value === target)) {
            message.error(`目标实体类型不存在：${target}（请先在某个模板里定义该实体类型）`);
            return;
          }
          const old = model.relations[editingItem.index] || {};
          model.relations[editingItem.index] = withoutDisplay({
            ...old, ...values, field_type: 'relation', targetClassCode: target,
          }) as PropertyItem;
        } else {
          const old = model.properties[editingItem.index] || {};
          model.properties[editingItem.index] = withoutDisplay({ ...old, ...values }) as PropertyItem;
        }
        payloadToSave = toPayload(currentPayload, model);
      }

      await updateKnowledgeTemplate(selectedTemplate.id, templateNameToSave, 'graph', payloadToSave);
      message.success('保存成功');
      setIsItemModalOpen(false);
      await fetchAll(selectedTemplate.id);
    } catch (error: unknown) {
      reportSaveError(error);
    }
  };

  const dictDisplayName = (b: DictBindingRow) =>
    categoryLabels[b.category] || b.category_label || b.dict_name || b.dict_code || '未配置';

  // ── 弹窗集合 ────────────────────────────────────────────────────────────

  const modals = (
    <>
      <GroupModal
        groupModalMode={groupModalMode}
        groupForm={groupForm}
        groupSaving={groupSaving}
        templates={templates}
        sources={dictSources}
        onOk={() => void handleGroupSave()}
        onCancel={() => setGroupModalMode(null)}
      />

      <BasicInfoModal
        basicMode={basicMode}
        open={isBasicModalOpen}
        basicForm={basicForm}
        groupOptions={groupOptions}
        onOk={() => void handleBasicOk()}
        onCancel={() => setIsBasicModalOpen(false)}
      />

      <ItemModal
        editingItem={editingItem}
        open={isItemModalOpen}
        itemForm={itemForm}
        classOptions={classOptions}
        promptDefaults={promptDefaults}
        relationPropertyForm={relationPropertyForm}
        relationPropertyIndex={relationPropertyIndex}
        onOk={() => void handleItemOk()}
        onCancel={() => setIsItemModalOpen(false)}
        onOpenAddProperty={() => { setAddPropValues([]); setAddPropOpen(true); }}
        onOpenAddRelation={() => { setAddRelTargets([]); setAddRelOpen(true); }}
        onOpenRelationProperties={openRelationProperties}
        onSaveRelationProperties={() => void saveRelationProperties()}
        onCloseRelationProperties={() => setRelationPropertyIndex(null)}
      />

      <AddPropertyModal
        open={addPropOpen}
        values={addPropValues}
        propertyLibrary={propertyLibrary}
        onChange={(values) => setAddPropValues(values as string[])}
        onOk={handleAddProperties}
        onCancel={() => { setAddPropOpen(false); setAddPropValues([]); }}
      />

      <AddRelationModal
        open={addRelOpen}
        targets={addRelTargets}
        classOptions={classOptions}
        onChange={(values) => setAddRelTargets(values as string[])}
        onOk={handleAddRelations}
        onCancel={() => { setAddRelOpen(false); setAddRelTargets([]); }}
      />

      <Modal
        title={dictPack ? `字典数据 · ${dictPack.name}` : ''}
        open={dictPack !== null}
        onCancel={() => setDictPack(null)}
        footer={null}
        width={920}
        destroyOnClose
      >
        {dictPack && (
          <DictManager
            sourceCodes={dictPack.dict_sources}
            onImported={() => void fetchAll()}
          />
        )}
      </Modal>
    </>
  );

  // ── 第 3 层：模型结构与抽取闭包详情 ─────────────────────────────────────

  if (selectedTemplate) {
    const gid = activePackId || templateGroup(selectedTemplate);
    const groupName = groupNameMap[gid] || gid;
    const binding = pageModel?.code ? dictBindingMap[pageModel.code] : undefined;
    return (
      <>
        <TemplateDetailView
          selectedTemplate={selectedTemplate}
          pageModel={pageModel}
          groupBreadcrumb={groupName}
          dictBinding={binding}
          previewOpen={previewOpen}
          onTogglePreview={() => setPreviewOpen((v) => !v)}
          onBack={() => setSelectedTemplate(null)}
          onEditBasic={() => openBasicEdit(selectedTemplate)}
          onEditFullNode={openFullNodeEditor}
          onEditItem={openPropOrRelEditor}
        />
        {modals}
      </>
    );
  }

  // ── 第 2 层：某图谱分组下的实体类型列表 ──────────────────────────────────

  if (params.get('schema') === 'disease') {
    return <LayeredSchema openBase={id => {
      if (templateById[id]) setSelectedTemplate(templateById[id]);
      else message.warning('请刷新图谱模板列表');
    }} />;
  }

  if (activePack) {
    const activeReadiness = packReadiness[activePack.id];
    const activeDefaultTpl = activePack.default_template_id ? templateById[activePack.default_template_id] : undefined;
    const missingSources = activeReadiness?.sources?.filter((s) => !s.imported) ?? [];

    const modelColumns = [
      {
        title: '实体类型',
        dataIndex: 'name',
        render: (name: string, r: (typeof packModelRows)[number]) => (
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 500, color: '#0f172a' }}>{name}</span>
              {r.isDefault && (
                <span className="tpl-pill tpl-pill-gold">
                  <StarFilled style={{ fontSize: 11 }} />
                  默认入口
                </span>
              )}
            </div>
            <div className="tpl-code" style={{ marginTop: 2 }}>
              {r.code || '—'}
              {r.remark ? <span style={{ marginLeft: 8, fontFamily: 'inherit', color: '#94a3b8' }}>· {r.remark}</span> : null}
            </div>
          </div>
        ),
      },
      {
        title: '挂接字典',
        width: 240,
        render: (_: unknown, r: (typeof packModelRows)[number]) => {
          const b = r.binding;
          if (!b || !b.enabled) {
            return <span style={{ color: '#94a3b8', fontSize: 13 }}>不挂码</span>;
          }
          const dotClass = b.source_kind === 'local_dict'
            ? 'tpl-dot-info'
            : b.terms > 0
              ? 'tpl-dot-ok'
              : 'tpl-dot-warn';
          const label = dictDisplayName(b);
          return (
            <Link
              to={b.category ? `/dict/bindings?category=${encodeURIComponent(b.category)}` : '/dict/bindings'}
              style={{ color: '#334155', fontSize: 13 }}
            >
              <Tooltip title={`${label}（${b.terms.toLocaleString()} 词条）· 点击查看字典词条`}>
                <span className="tpl-meta-item">
                  <span className={`tpl-dot ${dotClass}`} />
                  <span>{label}</span>
                </span>
              </Tooltip>
            </Link>
          );
        },
      },
      {
        title: <Tooltip title={modelRelationsHint}>属性 / 关联实体类型 / 关系</Tooltip>,
        width: 185,
        align: 'right' as const,
        render: (_: unknown, r: (typeof packModelRows)[number]) => (
          <span style={{ fontVariantNumeric: 'tabular-nums', color: '#475569', fontSize: 13 }}>
            {r.propertyCount} / {r.relatedClassCount} / {r.relationCount}
          </span>
        ),
      },
      {
        title: '操作',
        width: 240,
        align: 'right' as const,
        render: (_: unknown, r: (typeof packModelRows)[number]) => (
          <Space size={2}>
            <Button type="link" size="small" onClick={() => setSelectedTemplate(r.template)}>结构</Button>
            <Button type="link" size="small" onClick={() => openBasicEdit(r.template)}>编辑</Button>
            {!r.isDefault && (
              <Button
                type="link"
                size="small"
                disabled={savingDefault}
                onClick={() => void handleSetDefault(r.template, activePack.id)}
              >
                设为默认
              </Button>
            )}
            <Popconfirm
              title={`删除实体类型「${r.name}」？`}
              description="已抽取的图谱数据不受影响；如被设为默认入口将自动清空引用。"
              okText="删除"
              okType="danger"
              cancelText="取消"
              onConfirm={() => void handleDeleteTemplate(r.template)}
            >
              <Button type="link" size="small" danger>删除</Button>
            </Popconfirm>
          </Space>
        ),
      },
    ];

    return (
      <>
        <div className="tpl-main">
          <div className="tpl-main-header">
            <div style={{ minWidth: 0 }}>
              <div className="tpl-main-title-row">
                <Button
                  type="text"
                  size="small"
                  icon={<ArrowLeftOutlined />}
                  onClick={() => { setActivePackId(''); modelsSearch.bar.onReset(); }}
                  style={{ paddingInline: 6 }}
                >
                  图谱模板
                </Button>
                <span style={{ color: '#cbd5e1' }}>/</span>
                <h2 className="tpl-main-title">{groupLabel(activePack.name)}</h2>
                {activePack.id === "disease" && <Link to="/templates/graph?schema=disease">通用 / 心血管 / HCM 分层管理</Link>}
              </div>
              <div className="tpl-meta-row" style={{ paddingLeft: 6 }}>
                <span className="tpl-meta-item">
                  <span className={`tpl-dot ${activeDefaultTpl ? 'tpl-dot-ok' : 'tpl-dot-warn'}`} />
                  {activeDefaultTpl ? (
                    <span>默认入口：<strong style={{ color: '#334155', fontWeight: 500 }}>{stripModelSuffix(activeDefaultTpl.name)}</strong></span>
                  ) : (
                    <Button type="link" size="small" style={{ padding: 0, height: 'auto', fontSize: 12.5 }} onClick={() => openGroupModal('edit', activePack.id)}>
                      未配置默认入口（点击配置）
                    </Button>
                  )}
                </span>
                <span className="tpl-meta-item">
                  <span className={`tpl-dot ${missingSources.length === 0 && activePack.dict_sources.length > 0 ? 'tpl-dot-ok' : 'tpl-dot-warn'}`} />
                  <span>
                    字典域：{activePack.dict_sources.length} 源
                    {activeReadiness ? ` · ${countDictTerms(activeReadiness).toLocaleString()} 词条` : ''}
                    {missingSources.length > 0 ? `（${missingSources.length} 源待导入）` : ''}
                  </span>
                </span>
              </div>
            </div>

            <Space size={8} wrap>
              <Button
                icon={<DatabaseOutlined />}
                disabled={activePack.dict_sources.length === 0}
                onClick={() => setDictPack(activePack)}
              >
                字典数据
              </Button>
              <Button icon={<SettingOutlined />} onClick={() => openGroupModal('edit', activePack.id)}>
                配置
              </Button>
              <Button type="primary" icon={<PlusOutlined />} onClick={openBasicAdd}>
                新建实体类型
              </Button>
            </Space>
          </div>

          <div className="tpl-toolbar">
            <QueryBar {...modelsSearch.bar}>
              <Input allowClear placeholder="搜索实体名称、编码或备注" value={modelsSearch.draft.text}
                onChange={e => modelsSearch.update({ text: e.target.value })} style={{ width: 280 }} />
            </QueryBar>
            <Space size={10}>
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                共 {packModelRows.length} 个实体类型
              </Typography.Text>
              <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => void fetchAll()}>
                刷新
              </Button>
            </Space>
          </div>

          <div className="tpl-table-wrap">
            <SeqTable
              className="borderless-table"
              scroll={{ x: 970 }}
              size="middle"
              loading={loading}
              columns={modelColumns}
              dataSource={packModelRows}
              expandable={{
                expandedRowRender: (row: (typeof packModelRows)[number]) => {
                  const schema = toPageModel(row.template.payload);
                  return <div style={{ padding: 12 }}>
                    <b>实体属性　</b>{schema.properties.map(p => p.name || p.code).join('、') || '暂无'}
                    <h4>起始实体 → 关系 → 目标实体</h4>
                    {schema.relations.length === 0 && '暂无关系'}
                    {schema.relations.map((rel, index) => (
                      <div key={index} style={{ paddingBlock: 6, borderTop: '1px solid #e4e9ef' }}>
                        {row.name} → <strong>{rel.name || rel.code}</strong> → {entityNames.get(rel.targetClassCode || '') || rel.targetClassCode || '不限'}
                        <div style={{ color: '#526879' }}>关系属性　{rel.rel_properties?.map(p => p.name || p.code).join('、') || '暂无'}</div>
                      </div>
                    ))}
                  </div>;
                },
              }}
              pagination={{ current: modelPage, onChange: setModelPage, pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
              onRow={(r) => ({ onDoubleClick: () => setSelectedTemplate(r.template), style: { cursor: 'pointer' } })}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该图谱分组下暂无实体类型" /> }}
            />
          </div>
        </div>
        {modals}
      </>
    );
  }

  // ── 第 1 层：图谱分组列表 ────────────────────────────────────────────────

  const packColumns = [
    {
      title: '图谱分组',
      dataIndex: 'name',
      render: (name: string, g: GraphTemplateGroup) => (
        <div>
          <span style={{ fontWeight: 500, color: '#0f172a', fontSize: 14 }}>{groupLabel(name)}</span>
          {g.description && (
            <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>{g.description}</div>
          )}
        </div>
      ),
    },
    {
      title: '实体类型数',
      width: 90,
      align: 'right' as const,
      render: (_: unknown, g: GraphTemplateGroup) => (
        <span style={{ fontVariantNumeric: 'tabular-nums', color: '#334155' }}>
          {groupCounts[g.id] ?? 0}
        </span>
      ),
    },
    {
      title: <Tooltip title="统计分组内所有实体类型的定义，按声明次数累计">关系 / 实体属性 / 关系属性</Tooltip>,
      width: 215,
      align: 'right' as const,
      render: (_: unknown, g: GraphTemplateGroup) => {
        const schemas = templates.filter(t => templateGroup(t) === g.id).map(t => toPageModel(t.payload));
        const relations = schemas.flatMap(m => m.relations);
        return [relations.length, schemas.reduce((n,m) => n + m.properties.length, 0),
          relations.reduce((n,r) => n + (r.rel_properties?.length || 0), 0)].join(' / ');
      },
    },
    {
      title: '字典词条',
      width: 126,
      align: 'right' as const,
      render: (_: unknown, g: GraphTemplateGroup) => {
        const rd = packReadiness[g.id];
        const missing = rd?.sources?.filter((src) => !src.imported).length ?? 0;
        if (!g.categories.length && !g.dict_sources.length) {
          return <span style={{ color: '#94a3b8' }}>—</span>;
        }
        return (
          <span style={{ fontVariantNumeric: 'tabular-nums', color: missing > 0 ? '#d97706' : '#334155' }}>
            {rd ? countDictTerms(rd).toLocaleString() : '—'}
            {missing > 0 ? <span style={{ fontSize: 12, marginLeft: 4 }}>（{missing} 源待导入）</span> : null}
          </span>
        );
      },
    },
    {
      title: '默认起始实体',
      width: 142,
      render: (_: unknown, g: GraphTemplateGroup) => {
        const defTpl = g.default_template_id ? templateById[g.default_template_id] : undefined;
        if (defTpl) {
          return (
            <span className="tpl-meta-item" style={{ color: '#334155', fontSize: 13 }}>
              <span className="tpl-dot tpl-dot-ok" />
              <span>{stripModelSuffix(defTpl.name)}</span>
            </span>
          );
        }
        return (
          <span className="tpl-meta-item" style={{ color: '#d97706', fontSize: 13 }}>
            <span className="tpl-dot tpl-dot-warn" />
            <span>未配置</span>
          </span>
        );
      },
    },
    {
      title: '操作',
      width: 224,
      align: 'right' as const,
      render: (_: unknown, g: GraphTemplateGroup) => (
        <Space size={2} wrap>
          {g.id === "disease" && <Link to="/templates/graph?schema=disease">分层管理</Link>}
          <Button type="link" size="small" onClick={() => setActivePackId(g.id)}>
            实体类型
          </Button>
          <Button
            type="link"
            size="small"
            disabled={g.dict_sources.length === 0}
            onClick={() => setDictPack(g)}
          >
            字典数据
          </Button>
          <Button type="link" size="small" onClick={() => openGroupModal('edit', g.id)}>
            配置
          </Button>
          {!g.is_builtin && (
            <Popconfirm
              title={`删除图谱分组「${g.name}」？`}
              description="需先清空该模板下的实体类型后方可删除"
              okText="删除"
              okType="danger"
              cancelText="取消"
              onConfirm={() => void handleDeleteGroup(g)}
            >
              <Button type="link" size="small" danger>删除</Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  return (
    <>
      <div className="tpl-main">
        <div className="tpl-main-header">
          <div>
            <h2 className="tpl-main-title">图谱模板</h2>
            <div className="tpl-meta-row">
              <span>选择分组，展开实体类型查看三元组、实体属性和关系属性。</span>
            </div>
          </div>
          <Space size={8}>
            <Link to="/templates/graph?schema=disease">疾病图谱 · 通用 / 心血管 / HCM 分层管理</Link>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void fetchAll()}>
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openGroupModal('add')}>
              新建图谱分组
            </Button>
          </Space>
        </div>

        <div className="tpl-toolbar">
          <QueryBar {...packsSearch.bar}>
            <Input allowClear placeholder="搜索图谱分组名称或说明" value={packsSearch.draft.text}
              onChange={e => packsSearch.update({ text: e.target.value })} style={{ width: 280 }} />
          </QueryBar>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            共 {filteredPacks.length} 个图谱分组
          </Typography.Text>
        </div>

        <div className="tpl-table-wrap">
          <SeqTable<GraphTemplateGroup>
            className="borderless-table"
            size="middle"
            rowKey="id"
            loading={loading}
            columns={packColumns}
            tableLayout="fixed"
            scroll={{ x: 980 }}
            dataSource={filteredPacks}
            pagination={{ current: packPage, onChange: setPackPage, defaultPageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
            onRow={(g) => ({ onDoubleClick: () => setActivePackId(g.id), style: { cursor: 'pointer' } })}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无图谱分组" /> }}
          />
        </div>
      </div>
      {modals}
    </>
  );
}
