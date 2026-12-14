import type { DocumentItem } from '../types';

export function parseStatus(status: string) {
  if (status === 'failed') return { text: '解析失败', color: 'red' };
  if (status === 'parsing') return { text: '解析中', color: 'processing' };
  if (['parsed', 'indexing', 'indexed'].includes(status)) return { text: '解析完成', color: 'green' };
  return { text: '待解析', color: 'blue' };
}

export function extractionSummary(doc: DocumentItem) {
  const quality = doc.parse_quality;
  const scope = quality?.extraction_scope;
  if (!['parsed', 'indexing', 'indexed'].includes(doc.status)) {
    return { text: '尚未完成解析，抽取范围待评估', blocked: true, partial: false };
  }
  if (quality?.extraction_blocked || scope?.mode === 'blocked' || doc.dropped_pages?.length) {
    return { text: '当前解析结果暂不可用于抽取，请查看原因并重新解析', blocked: true, partial: false };
  }
  if (!doc.chunk_count) {
    return { text: '暂无可用于抽取的切片，请检查原文并重新解析', blocked: true, partial: false };
  }
  if (scope?.mode === 'partial') {
    return {
      text: `本次可使用 ${scope.eligible_chunks}/${doc.chunk_count} 个切片，${scope.excluded_chunks} 个切片未参与抽取`,
      blocked: false, partial: true,
    };
  }
  return { text: `本次可使用全部 ${doc.chunk_count} 个切片`, blocked: false, partial: false };
}
