export interface RelationPropertyDefinition {
  code: string;
  name: string;
  type: string;
  order?: number;
  options?: string[];
}

export function readRelationProperties(raw: any): RelationPropertyDefinition[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(field => ({
    ...field,
    code: String(field.code || field.id || '').trim(),
    name: String(field.name || field.label || field.code || '').trim(),
    type: field.type || field.field_type || 'string',
  })).sort((a, b) => (a.order || 0) - (b.order || 0));
}
