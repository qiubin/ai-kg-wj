import type { BaseOptionType, SearchConfig } from 'antd/es/select';

/** Extract plain searchable text from an Ant Design Select option's label or children. */
export function extractOptionSearchText(option?: BaseOptionType): string {
  const source: unknown = option?.label ?? option?.children;
  if (typeof source === 'string' || typeof source === 'number') {
    return String(source);
  }
  if (Array.isArray(source)) {
    return source
      .filter((part): part is string | number => typeof part === 'string' || typeof part === 'number')
      .map(String)
      .join('');
  }
  return '';
}

/** Case-insensitive, trimmed substring filter matching only the option's displayed label text. */
export function filterSelectOptionByLabel(input: string, option?: BaseOptionType): boolean {
  const query = input.trim().toLowerCase();
  if (!query) return true;
  return extractOptionSearchText(option).toLowerCase().includes(query);
}

/** Shared Ant Design v6 `showSearch` configuration for query/filter Select dropdowns. */
export const SEARCHABLE_SELECT: SearchConfig<BaseOptionType> = {
  optionFilterProp: 'label',
  filterOption: filterSelectOptionByLabel,
};
