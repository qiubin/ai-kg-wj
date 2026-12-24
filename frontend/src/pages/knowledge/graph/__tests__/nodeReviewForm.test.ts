import { describe, expect, it } from 'vitest';
import { adoptedAiPatchKeys, applyNodePropertyPatches, nodeReviewProperties } from '../nodeReviewForm';

const patches = [
  { key: 'definition', label: '定义', action: 'update' as const, value: '心肌的缺血性坏死' },
  { key: 'symptom', label: '症状', action: 'add' as const, value: '胸痛' },
  { key: 'oldField', label: '旧字段', action: 'clear' as const, value: '' },
];

describe('adoptedAiPatchKeys', () => {
  it('回填后原样保存：全部算采纳', () => {
    const saved = nodeReviewProperties(applyNodePropertyPatches(
      [{ key: 'definition', value: '旧定义' }, { key: 'oldField', value: '待清' }],
      patches,
    ));
    expect(adoptedAiPatchKeys(patches, saved)).toEqual(['definition', 'symptom', 'oldField']);
  });

  it('人工改过的字段不算采纳，没动的仍算', () => {
    const saved = nodeReviewProperties(applyNodePropertyPatches([{ key: 'oldField', value: '待清' }], patches));
    saved.definition = '人工改写后的定义';
    expect(adoptedAiPatchKeys(patches, saved)).toEqual(['symptom', 'oldField']);
  });

  it('建议清空的字段被人工保留时不算采纳', () => {
    const saved = { definition: '心肌的缺血性坏死', symptom: '胸痛', oldField: '人工保留' };
    expect(adoptedAiPatchKeys(patches, saved)).toEqual(['definition', 'symptom']);
  });

  it('没有回填过 AI 建议时不记任何字段', () => {
    expect(adoptedAiPatchKeys(undefined, { definition: 'x' })).toEqual([]);
    expect(adoptedAiPatchKeys([], { definition: 'x' })).toEqual([]);
  });
});
