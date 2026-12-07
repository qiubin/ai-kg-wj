import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Checkbox, Input, Select, Space, Typography } from 'antd';
import type { DocumentItem } from '../../../types';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import { DEFAULT_FILTERS } from './constants';

export function FilterToolbar({
  docs,
  filters,
  onChange,
  onReset,
  nodeTypeOptions,
  counts,
  filteredCount,
  selectedCount,
  extraRight,
}: {
  docs: DocumentItem[];
  filters: typeof DEFAULT_FILTERS;
  onChange: (next: typeof DEFAULT_FILTERS) => void;
  onReset: () => void;
  nodeTypeOptions: { value: string; label: string }[];
  counts: { all: number; pending: number; unsynced: number; synced: number; rejected?: number; ai_uncertain?: number; unattached?: number };
  filteredCount: number;
  selectedCount: number;
  extraRight?: React.ReactNode;
}) {
  const hasFilter = Boolean(
    filters.status !== DEFAULT_FILTERS.status
    || filters.nodeType !== DEFAULT_FILTERS.nodeType
    || filters.docId
    || filters.keyword.trim()
    || filters.aiUncertain,
  );

  return (
    <div className="tpl-toolbar">
      <Space size={8} wrap>
        <Select
          style={{ width: 165 }}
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
            { value: 'pending', label: `有问题 (${counts.pending})` },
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
          style={{ width: 175 }}
          value={filters.nodeType}
          onChange={(val) => onChange({ ...filters, nodeType: val })}
          allowClear
          showSearch={SEARCHABLE_SELECT}
          options={nodeTypeOptions}
        />
        <Select
          placeholder="全部来源文档"
          style={{ width: 220 }}
          value={filters.docId}
          onChange={(val) => onChange({ ...filters, docId: val })}
          allowClear
          showSearch={SEARCHABLE_SELECT}
          options={docs.map((d) => ({ value: d.id, label: d.filename }))}
        />
        <Input
          placeholder="搜索实体名称或编码"
          prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
          style={{ width: 210 }}
          value={filters.keyword}
          onChange={(e) => onChange({ ...filters, keyword: e.target.value })}
          allowClear
        />
        {hasFilter && (
          <Button size="small" type="text" icon={<ReloadOutlined />} onClick={onReset}>
            重置
          </Button>
        )}
      </Space>

      <Space size={10} wrap>
        {extraRight}
        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          {selectedCount > 0 ? `已选 ${selectedCount} 项 · ` : ''}共 {filteredCount} 条
        </Typography.Text>
      </Space>
    </div>
  );
}
