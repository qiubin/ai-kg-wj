import type { FormInstance } from 'antd';
import type { PropertyPatchItem } from '../NodeAiReview';
import type { NodeTableRow } from './nodeTableColumns';

interface PropertyField {
  key?: string;
  value?: string;
}

export function populateNodeReviewForm(form: FormInstance, node: NodeTableRow) {
  form.setFieldsValue({
    name: node.name || '',
    label: node.label || '',
    code: String(node.dict_term_code || '').trim() || String(node.properties?.code || ''),
    properties: Object.entries(node.properties || {}).map(([key, value]) => ({ key, value: String(value ?? '') })),
  });
}

export function nodeReviewProperties(fields: PropertyField[] = []) {
  const entries = fields.flatMap((field) => {
    const key = field?.key?.trim();
    return key ? [[key, field.value ?? ''] as const] : [];
  });
  return Object.fromEntries(entries);
}

export function applyNodePropertyPatches(fields: PropertyField[], patches: PropertyPatchItem[]) {
  const next = [...fields];
  for (const patch of patches) {
    const index = next.findIndex((field) => field?.key === patch.key);
    if (patch.action === 'clear') {
      if (index >= 0) next.splice(index, 1);
    } else if (index >= 0) {
      next[index] = { key: patch.key, value: patch.value };
    } else {
      next.push({ key: patch.key, value: patch.value });
    }
  }
  return next;
}

/**
 * 回填到表单后保存时，哪些字段的值仍是 AI 建议的原值。
 * 人工改过的不算采纳；建议清空的字段，保存结果里没有这个键才算采纳。
 */
export function adoptedAiPatchKeys(
  patches: PropertyPatchItem[] | undefined,
  saved: Record<string, unknown>,
): string[] {
  if (!patches?.length) return [];
  const keys: string[] = [];
  for (const patch of patches) {
    if (patch.action === 'clear') {
      if (!(patch.key in saved)) keys.push(patch.key);
      continue;
    }
    if (String(saved[patch.key] ?? '') === String(patch.value ?? '')) keys.push(patch.key);
  }
  return keys;
}
