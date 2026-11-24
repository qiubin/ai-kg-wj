interface GraphAsset {
  id: string;
  label?: string | null;
  dict_code?: string | null;
  dict_term_code?: string | null;
}

export type DiseaseAssetRow<T extends GraphAsset> = T & { diseaseSources?: T[] };

export function groupDiseaseAssetRows<T extends GraphAsset>(nodes: T[]): DiseaseAssetRow<T>[] {
  const groups = new Map<string, T[]>();
  const ordered: (T | string)[] = [];

  for (const node of nodes) {
    const code = node.dict_term_code?.trim();
    if (node.label?.trim().toLowerCase() !== 'disease' || !code) {
      ordered.push(node);
      continue;
    }

    const key = JSON.stringify([node.dict_code?.trim() || '', code]);
    const group = groups.get(key);
    if (group) {
      group.push(node);
    } else {
      groups.set(key, [node]);
      ordered.push(key);
    }
  }

  return ordered.map(entry => {
    if (typeof entry !== 'string') return entry;
    const sources = groups.get(entry)!;
    const representative = sources[0];
    if (sources.length === 1) return representative;
    return { ...representative, id: `disease:${entry}`, diseaseSources: sources };
  });
}
