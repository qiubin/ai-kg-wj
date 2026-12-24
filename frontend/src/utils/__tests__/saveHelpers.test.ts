import { describe, expect, it, vi } from 'vitest';

// antd message 依赖浏览器环境，测试环境用桩替换
vi.mock('antd', () => ({ message: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() } }));

import { applyTouchedLists, buildPromptConfig, duplicateMessage, findBadTarget, mergeSelectedProperties, mergeSelectedRelations } from '../../pages/knowledge/graphTemplates/saveHelpers';
import { countModelRelations, toPageModel, toPayload } from '../../pages/knowledge/graphTemplates/modelUtils';
import type { PageModel, PropertyDef, PropertyItem } from '../../pages/knowledge/graphTemplates/modelUtils';

const basePayload = {
  node_classes: [
    {
      classCode: 'Disease',
      className: '疾病',
      properties: [
        { id: 'code', label: '编码', type: 'string', order: 1 },
        { id: 'name', label: '名称', type: 'string', order: 2 },
      ],
    },
  ],
  relation_templates: [
    { relationCode: 'Disease_HAS_Drug', relationName: '用药', targetClassCode: 'Drug', order: 1 },
  ],
};

const model = (over: Partial<PageModel> = {}): PageModel => ({
  code: 'Disease',
  name: '疾病',
  order: 1,
  remark: '',
  parentCode: 'NODE',
  parentName: '图谱节点标签',
  properties: [
    { name: '编码', code: 'code', order: 1, field_type: 'string' },
    { name: '名称', code: 'name', order: 2, field_type: 'string' },
  ],
  relations: [
    { name: '用药', code: 'Disease_HAS_Drug', order: 1, field_type: 'relation', targetClassCode: 'Drug' },
  ],
  ...over,
});

describe('模板关系统计', () => {
  it('同一目标节点类只计一次，每条关系定义单独计数', () => {
    const { relations } = toPageModel({
      ...basePayload,
      relation_templates: [
        ...basePayload.relation_templates,
        { relation_code: 'Disease_AVOIDS_Drug', target_class_code: 'Drug' },
        { relationCode: 'Disease_HAS_Symptom', targetClassCode: 'Symptom' },
        { relationCode: 'Disease_RELATED_TO', targetClassCode: ' ' },
      ],
    });

    expect(countModelRelations(relations)).toEqual({ relatedClassCount: 2, relationCount: 4 });
  });

  it('兼容旧模板，只统计关系字段', () => {
    const { relations } = toPageModel({
      node_label: 'Disease',
      properties: [
        { code: 'name', field_type: 'string' },
        { code: 'Disease_HAS_Drug', field_type: 'relation', targetClassCode: 'Drug' },
      ],
    });

    expect(countModelRelations(relations)).toEqual({ relatedClassCount: 1, relationCount: 1 });
  });
});

describe('toPayload 防整体覆盖清空', () => {
  it('空模型快照（未加载出内容）时保留原属性/关系，仅允许改 code/name', () => {
    const empty = model({ properties: [], relations: [], code: 'Disease2', name: '疾病2' });
    const next = toPayload(basePayload, empty);
    expect(next.node_classes[0].classCode).toBe('Disease2');
    expect(next.node_classes[0].className).toBe('疾病2');
    expect(next.node_classes[0].properties).toHaveLength(2);
    expect(next.relation_templates).toHaveLength(1);
  });

  it('用户明确删光（allowEmpty）时允许保存空列表', () => {
    const empty = model({ properties: [], relations: [] });
    const next = toPayload(basePayload, empty, true);
    expect(next.node_classes[0].properties).toHaveLength(0);
    expect(next.relation_templates).toHaveLength(0);
  });

  it('正常编辑：按模型内容覆盖、同步双键且不残留旧字段', () => {
    const edited = model({
      properties: [{ name: '新属性', code: 'new_prop', order: 1, field_type: 'number', required: false }],
      relations: [],
    });
    const next = toPayload(basePayload, edited, true);
    expect(next.node_classes[0].properties).toEqual([
      expect.objectContaining({
        id: 'new_prop',
        code: 'new_prop',
        label: '新属性',
        name: '新属性',
        type: 'number',
        field_type: 'number',
        required: false,
      }),
    ]);
    expect(next.node_classes[0].properties[0]).not.toHaveProperty('display');
    expect(next.relation_templates).toHaveLength(0);
    expect(next).not.toHaveProperty('node_label');
  });

  it('编辑同步模板属性名时同步覆盖 name/label 与 type/field_type，不产生双键分裂', () => {
    const syncedPayload = {
      node_classes: [
        {
          classCode: 'Disease',
          className: '疾病',
          properties: [
            { id: 'icd10', code: 'icd10', label: '旧名称', name: '旧名称', type: 'string', field_type: 'string', order: 1 },
          ],
        },
        { classCode: 'ExtraClass', className: '保留类', properties: [] },
      ],
      relation_templates: [],
    };
    const edited = model({
      properties: [{ name: '新名称', code: 'icd10', order: 1, field_type: 'textarea', required: true }],
      relations: [],
    });
    const next = toPayload(syncedPayload, edited, true);
    expect(next.node_classes).toHaveLength(2);
    expect(next.node_classes[1].classCode).toBe('ExtraClass');
    expect(next.node_classes[0].properties[0]).toMatchObject({
      id: 'icd10',
      code: 'icd10',
      label: '新名称',
      name: '新名称',
      type: 'textarea',
      field_type: 'textarea',
    });
    expect(next.node_classes[0].properties[0]).not.toHaveProperty('required');
  });
});

describe('applyTouchedLists', () => {
  const form = { getFieldValue: () => undefined } as never;

  it('未碰过的面板保留原数据（不当作用户清空）', () => {
    const m = model();
    applyTouchedLists({}, form, m);
    expect(m.properties).toHaveLength(2);
    expect(m.relations).toHaveLength(1);
  });

  it('碰过的属性面板按提交值覆盖并重排 order', () => {
    const m = model();
    applyTouchedLists({ node_properties: [{ name: 'X', code: 'x', field_type: 'string' }] }, form, m);
    expect(m.properties).toHaveLength(1);
    expect(m.properties[0]).toEqual(expect.objectContaining({ name: 'X', code: 'x', order: 1, field_type: 'string' }));
  });
});

describe('buildPromptConfig 合并', () => {
  const defaults = { graph_system: '默认系统词', graph_instruction: '默认指令词' };

  it('与默认值完全相同 -> null（视为未覆盖）', () => {
    expect(buildPromptConfig({ prompt_system: '默认系统词', prompt_instruction: '默认指令词' }, defaults)).toBeNull();
  });

  it('空字符串不落入覆盖', () => {
    expect(buildPromptConfig({ prompt_system: '', prompt_instruction: '' }, defaults)).toBeNull();
  });

  it('仅真正改过的 key 落到模板覆盖', () => {
    const cfg = buildPromptConfig({ prompt_system: '自定义系统词', prompt_instruction: '默认指令词' }, defaults);
    expect(cfg).toEqual({ system: '自定义系统词' });
  });

  it('few_shot_examples 过滤空条目', () => {
    const cfg = buildPromptConfig(
      { few_shot_examples: [{ input: 'i', output: 'o' }, {}, { input: '', output: '' }] },
      defaults,
    );
    expect(cfg).toEqual({ few_shot_examples: [{ input: 'i', output: 'o' }] });
  });
});

describe('merge 辅助函数', () => {
  const lib: PropertyDef[] = [
    { key: 'code|编码', name: '编码', code: 'code', field_type: 'string' },
    { key: 'age|年龄', name: '年龄', code: 'age', field_type: 'number' },
  ];

  it('mergeSelectedProperties：去重（名称/编码）并跳过', () => {
    const { list, skipped } = mergeSelectedProperties(
      [{ name: '编码', code: 'code', order: 1, field_type: 'string' }],
      ['age|年龄', 'code|编码'],
      lib,
    );
    expect(list.map((p: PropertyItem) => p.code)).toEqual(['code', 'age']);
    expect(list[1].order).toBe(2);
    expect(skipped).toBe(1);
  });

  it('mergeSelectedRelations：生成唯一关系编码，目标去重', () => {
    const { list, skipped } = mergeSelectedRelations(
      [],
      ['Drug', 'Drug', 'Symptom'],
      [{ value: 'Drug', label: '药品 (Drug)' }, { value: 'Symptom', label: '症状 (Symptom)' }],
      'Disease',
    );
    expect(list.map((r: PropertyItem) => r.code)).toEqual(['DISEASE_HAS_DRUG', 'DISEASE_HAS_SYMPTOM']);
    expect(list[0].targetClassCode).toBe('Drug');
    expect(skipped).toBe(1);
  });

  it('duplicateMessage：空值/重复编码/重复名称给出提示', () => {
    expect(duplicateMessage([{ name: '', code: 'x', order: 1, field_type: 'string' }], '属性')).toContain('空');
    expect(duplicateMessage([
      { name: 'a', code: 'c1', order: 1, field_type: 'string' },
      { name: 'b', code: 'c1', order: 2, field_type: 'string' },
    ], '属性')).toContain('编码重复');
    expect(duplicateMessage([
      { name: 'a', code: 'c1', order: 1, field_type: 'string' },
      { name: 'a', code: 'c2', order: 2, field_type: 'string' },
    ], '属性')).toContain('名称重复');
    expect(duplicateMessage([{ name: 'a', code: 'c1', order: 1, field_type: 'string' }], '属性')).toBe('');
  });

  it('findBadTarget：关系指向不存在的类时返回该条', () => {
    const rels: PropertyItem[] = [
      { name: 'ok', code: 'r1', order: 1, field_type: 'relation', targetClassCode: 'Drug' },
      { name: 'bad', code: 'r2', order: 2, field_type: 'relation', targetClassCode: 'Ghost' },
    ];
    expect(findBadTarget(rels, new Set(['Drug']))?.code).toBe('r2');
    expect(findBadTarget(rels, new Set(['Drug', 'Ghost']))).toBeUndefined();
  });
});
