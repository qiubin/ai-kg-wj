import { describe, expect, it } from 'vitest';
import { groupDiseaseAssetRows } from '../../pages/knowledge/graph/diseaseAssetRows';

function disease(id: string, code = 'I21.900', dictionary = 'ICD10_DICT') {
  return {
    id,
    name: '急性心肌梗死',
    label: 'Disease',
    doc_id: `document-${id}`,
    dict_code: dictionary,
    dict_term_code: code,
  };
}

describe('groupDiseaseAssetRows', () => {
  it('brings matching standard codes together and keeps every source row', () => {
    const sources = ['2019', '2024', '2026', '2001'].map(id => disease(id));
    const stemi = disease('STEMI', 'I21.300x004');
    const nstemi = disease('NSTEMI', 'I21.401');
    const rows = groupDiseaseAssetRows([sources[0], stemi, ...sources.slice(1), nstemi]);

    expect(rows).toHaveLength(3);
    expect(rows[0].diseaseSources).toEqual(sources);
    expect(rows[0].id).not.toBe(sources[0].id);
    expect(groupDiseaseAssetRows([...sources].reverse())[0].id).toBe(rows[0].id);
    expect(rows.slice(1)).toEqual([stemi, nstemi]);
  });

  it('keeps unverified codes, other entity types, and other dictionaries separate', () => {
    const sources = [
      disease('verified'),
      { ...disease('unverified', ''), code: 'I21.900' },
      { ...disease('symptom'), label: 'Symptom' },
      disease('other-dictionary', 'I21.900', 'OTHER_DICT'),
    ];

    expect(groupDiseaseAssetRows(sources)).toEqual(sources);
  });
});
