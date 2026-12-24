import { message } from 'antd';
import type { FormInstance } from 'antd';
import {
  normalizeOrder,
  withoutDisplay,
  type PageModel,
  type PropertyDef,
  type PropertyItem,
} from './modelUtils';

/** 手输顺序已在 modelUtils.normalizeOrder。 */

// ── 现有定义库：全部图谱模板的属性并集 ──
export function buildPropertyLibrary(templates: any[]): PropertyDef[] {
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
}

export function buildClassOptions(templates: any[]): { value: string; label: string }[] {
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
}

// ── 添加属性 / 关系：纯合并逻辑，弹窗确认时调用 ──

export function mergeSelectedProperties(
  current: PropertyItem[],
  addPropValues: string[],
  propertyLibrary: PropertyDef[],
): { list: PropertyItem[]; skipped: number } {
  const codes = new Set(current.map((item) => item.code).filter(Boolean));
  const names = new Set(current.map((item) => item.name).filter(Boolean));
  let order = current.reduce((max, item) => Math.max(max, Number(item?.order) || 0), 0) + 1;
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
  return { list: nextList, skipped };
}

export function mergeSelectedRelations(
  current: PropertyItem[],
  addRelTargets: string[],
  classOptions: { value: string; label: string }[],
  currentCode: string,
): { list: PropertyItem[]; skipped: number } {
  const existingTargets = new Set(
    current.map((item) => String(item.targetClassCode || '').trim()).filter(Boolean),
  );
  const codes = new Set(current.map((item) => item.code).filter(Boolean));
  const names = new Set(current.map((item) => item.name).filter(Boolean));
  let order = current.reduce((max, item) => Math.max(max, Number(item?.order) || 0), 0) + 1;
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
  return { list: nextList, skipped };
}

// ── full_node 保存：合并"碰过"的属性/关系面板 ──

/** 折叠面板未打开时 Form.List 不会挂载，validateFields() 里就没有对应字段。
 *  这种"没碰过"的面板必须保留原数据，不能当作用户清空。 */
export function applyTouchedLists(values: any, itemForm: FormInstance, model: PageModel) {
  const existingProps = model.properties;
  const existingRels = model.relations;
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
}

/** 保存前校验：编码/名称不重复。 */
export function duplicateMessage(items: PropertyItem[], label: string): string {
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
}

export function findBadTarget(relations: PropertyItem[], classCodes: Set<string>): PropertyItem | undefined {
  return relations.find(
    relation => relation.targetClassCode && !classCodes.has(relation.targetClassCode),
  );
}

/** Build prompt_config：与默认值相同即视为"未覆盖"（这样默认提示词日后
 *  升级仍能生效），只有真正改过的内容才落到模板上。 */
export function buildPromptConfig(values: any, promptDefaults: Record<string, string>): Record<string, unknown> | null {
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
  return Object.keys(promptConfig).length > 0 ? promptConfig : null;
}

export function reportSaveError(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)
    ?.response?.data?.detail;
  message.error(typeof detail === 'string' && detail ? `保存失败：${detail}` : '保存失败，请检查表单');
}
