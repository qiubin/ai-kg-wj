import { QueryBar } from '../../../components/QueryBar';
import { Checkbox, Input, Select, Space, Typography } from 'antd';
import type { DocumentItem } from '../../../types';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import { DEFAULT_FILTERS } from './constants';

export function FilterToolbar({
  docs,
  filters,
  onChange,
  actions,
  loading,
  nodeTypeOptions,
  counts,
  filteredCount,
  selectedCount,
  extraRight,
}: {
  docs: DocumentItem[];
  filters: typeof DEFAULT_FILTERS;
  onChange: (next: typeof DEFAULT_FILTERS) => void;
  actions: Pick<React.ComponentProps<typeof QueryBar>, 'onReset' | 'onQuery' | 'dirty'>;
  loading: boolean;
  nodeTypeOptions: { value: string; label: string }[];
  counts: { all: number; pending: number; unsynced: number; synced: number; rejected?: number; ai_uncertain?: number; unattached?: number };
  filteredCount: number;
  selectedCount: number;
  extraRight?: React.ReactNode;
}) {
  return (
    <div className="tpl-toolbar">
      <QueryBar {...actions} loading={loading}>
        <Select
          style={{ width: 142 }}
          showSearch={SEARCHABLE_SELECT}
          value={filters.status}
          onChange={(val) =>
            onChange({
              ...filters,
              status: val,
              nodeType: val === 'unattached' ? undefined : filters.nodeType,
              aiUncertain: false,
            })
          }
          options={[
            { value: 'all', label: `全部状态 (${counts.all})` },
            { value: 'unsynced', label: `待同步 (${counts.unsynced})` },
            { value: 'synced', label: `已同步 (${counts.synced})` },
            { value: 'pending', label: `待处理 (${counts.pending})` },
            ...((counts.unattached || 0) > 0 || filters.status === 'unattached'
              ? [{ value: 'unattached', label: `未挂靠 (${counts.unattached || 0})` }]
              : []),
            { value: 'rejected', label: `已驳回 (${counts.rejected || 0})` },
          ]}
        />
        {filters.status === 'pending' && (counts.ai_uncertain || 0) > 0 && (
          <Checkbox
            checked={Boolean(filters.aiUncertain)}
            onChange={(e) => onChange({ ...filters, aiUncertain: e.target.checked })}
          >
            只看 AI 存疑 ({counts.ai_uncertain})
          </Checkbox>
        )}
        <Select
          placeholder="全部节点类型"
          style={{ width: 148 }}
          value={filters.nodeType}
          onChange={(val) => onChange({ ...filters, nodeType: val })}
          allowClear
          showSearch={SEARCHABLE_SELECT}
          options={nodeTypeOptions}
        />
        <Select
          placeholder="全部来源文档"
          style={{ width: 188 }}
          value={filters.docId}
          onChange={(val) => onChange({ ...filters, docId: val })}
          allowClear
          showSearch={SEARCHABLE_SELECT}
          options={docs.map((d) => ({ value: d.id, label: d.filename }))}
        />
        <Input
          placeholder="搜索实体名称或编码"
          style={{ width: 200 }}
          value={filters.keyword}
          onChange={(e) => onChange({ ...filters, keyword: e.target.value })}
          allowClear
        />
      </QueryBar>

      <Space size={10} wrap>
        {extraRight}
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {selectedCount > 0 ? `已选 ${selectedCount} 项 · ` : ''}共 {filteredCount} 条
        </Typography.Text>
      </Space>
    </div>
  );
}
