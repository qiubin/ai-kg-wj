import { describe, expect, it } from 'vitest';
import type { KnowledgeTemplate } from '../../api/knowledge';
import { defaultTemplateGroup, graphTemplateGroup, GRAPH_TEMPLATE_GROUPS } from '../graphTemplateGroups';

const template = (payload: Record<string, unknown>, managementGroup?: string): KnowledgeTemplate => ({
  id: 't1',
  name: '模板',
  payload: { ...payload, ...(managementGroup ? { management_group: managementGroup } : {}) },
} as unknown as KnowledgeTemplate);

describe('defaultTemplateGroup', () => {
  it('合法分组 id 原样返回', () => {
    expect(defaultTemplateGroup('tcm')).toBe('tcm');
    expect(defaultTemplateGroup('shared')).toBe('shared');
  });
  it('旧版子路径归并到一级分类', () => {
    expect(defaultTemplateGroup('disease/lab')).toBe('disease');
  });
  it('未知值回退 disease', () => {
    expect(defaultTemplateGroup('unknown')).toBe('disease');
    expect(defaultTemplateGroup('')).toBe('disease');
  });
});

describe('graphTemplateGroup 归包推断', () => {
  it('已保存 management_group 优先（含旧子路径折叠）', () => {
    expect(graphTemplateGroup(template({ node_label: 'Disease' }, 'tcm'))).toBe('tcm');
    expect(graphTemplateGroup(template({ node_label: 'Disease' }, 'disease/lab'))).toBe('disease');
  });
  it('无效 management_group 回退到按根类推断', () => {
    expect(graphTemplateGroup(template({ node_classes: [{ classCode: 'Disease' }] }, 'legacyGroup'))).toBe('disease');
  });
  it('根类 code 推断：公共类 -> shared，中医方剂 -> tcm，其余 -> disease', () => {
    expect(graphTemplateGroup(template({ node_classes: [{ classCode: 'Alias' }] }))).toBe('shared');
    expect(graphTemplateGroup(template({ node_classes: [{ class_code: 'CLINICAL_GUIDELINES' }] }))).toBe('shared');
    expect(graphTemplateGroup(template({ node_classes: [{ classCode: 'TcmPrescription' }] }))).toBe('tcm');
    expect(graphTemplateGroup(template({ node_classes: [{ classCode: 'Drug' }] }))).toBe('disease');
  });
  it('兼容 nodeClasses 驼峰与 node_label 兜底', () => {
    expect(graphTemplateGroup(template({ nodeClasses: [{ code: 'PopulationStratum' }] }))).toBe('shared');
    expect(graphTemplateGroup(template({ node_label: 'TcmPrescription' }))).toBe('tcm');
    expect(graphTemplateGroup(template({}))).toBe('disease');
  });
});

describe('GRAPH_TEMPLATE_GROUPS 种子', () => {
  it('id 唯一且与推断返回值一致', () => {
    const ids = GRAPH_TEMPLATE_GROUPS.map((g) => g.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const id of ids) expect(defaultTemplateGroup(id)).toBe(id);
  });
});
