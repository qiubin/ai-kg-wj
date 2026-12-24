export const jobStatuses = {
  running: { label: '排队中', color: 'processing' },
  parsing: { label: '解析中', color: 'processing' },
  extracting: { label: '抽取中', color: 'processing' },
  success: { label: '已完成', color: 'success' },
  failed: { label: '失败', color: 'error' },
};

export function jobSummary(status: string, message?: string | null) {
  const text = message?.trim() ?? '';
  const label = jobStatuses[status as keyof typeof jobStatuses]?.label;
  if (status === 'failed') return text || '抽取失败';
  if (status !== 'success') return label || '处理中';
  const nodes = text.match(/\bnodes=(\d+)/);
  const relations = text.match(/\brels=(\d+)/);
  const isolated = text.match(/已隔离\s*\d+\s*个切片/);
  return [
    nodes && `${nodes[1]} 个节点`, relations && `${relations[1]} 条关系`, isolated?.[0],
  ].filter(Boolean).join(' · ') || '抽取完成';
}
