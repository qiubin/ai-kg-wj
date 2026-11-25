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
