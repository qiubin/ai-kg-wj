import { expect, it } from 'vitest';
import { reviewThresholds } from '../EcgReview';

it('keeps the source age boundary and requires all measurement prerequisites', () => {
  const c = {
    kind: 'structured_ecg', same_exam: true, new_onset: true, minimum_adjacent_leads: 2,
    operator: '>=', unit: 'mm', other_limb_or_chest_except_v2_v3: 1,
    v2_v3: { male_age_cutoff: 40, male_below: 2.5, male_at_or_above: 2, female: 1.5 },
  };
  expect(reviewThresholds(c).map(r => r.value)).toEqual([1, 2.5, 2, 1.5]);
  expect(reviewThresholds(c)[2].label).toContain('≥ 40');
  for (const key of Object.keys(c)) expect(reviewThresholds({ ...c, [key]: undefined })).toEqual([]);
  expect(reviewThresholds({ ...c, unit: 'mV' })).toEqual([]);
  expect(reviewThresholds({ ...c, v2_v3: { ...c.v2_v3, female: null } })).toEqual([]);
});
