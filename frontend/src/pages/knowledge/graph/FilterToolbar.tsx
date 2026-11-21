import { CloudUploadOutlined, NodeIndexOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Divider, Input, Select, Space, Tooltip, Typography } from 'antd';
import type { DocumentItem } from '../../../types';
import { DEFAULT_FILTERS } from './constants';

export function FilterToolbar({
  docs,
  inputValues,
  setInputValues,
  setQueryFilters,
  nodeTypeOptions,
  selectedGraphNodesCount,
  onBatchAiReview,
  bizSyncing,
  allNodesCount,
  handleToolbarSync,
  selectedRowKeysCount,
  openMergeModal,
}: {
  docs: DocumentItem[];
  inputValues: typeof DEFAULT_FILTERS;
  setInputValues: React.Dispatch<React.SetStateAction<typeof DEFAULT_FILTERS>>;
  setQueryFilters: (filters: typeof DEFAULT_FILTERS) => void;
  nodeTypeOptions: { value: string; label: string }[];
  selectedGraphNodesCount: number;
  onBatchAiReview: () => void;
  bizSyncing: boolean;
  allNodesCount: number;
  handleToolbarSync: () => void;
  selectedRowKeysCount: number;
  openMergeModal: () => void;
}) {
  return (
    <div style={{ padding: '10px 14px', background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 12, marginBottom: 10 }}>

      <Space size="middle" wrap style={{ width: '100%' }}>
        <Select
          placeholder="源文档（全部）"
          style={{ width: 240 }}
          value={inputValues.docId}
          onChange={val => setInputValues(prev => ({ ...prev, docId: val }))}
          allowClear
          showSearch
          optionFilterProp="label"
          options={docs.map(d => ({ value: d.id, label: d.filename }))}
        />
        <Input
          placeholder="实体名称"
          prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
          style={{ width: 220, borderRadius: 99 }}
          value={inputValues.keyword}
          onChange={e => setInputValues(prev => ({ ...prev, keyword: e.target.value }))}
          onPressEnter={() => setQueryFilters({ ...inputValues })}
          allowClear
        />
        <Select
          placeholder="选择节点类型"
          style={{ width: 200 }}
          value={inputValues.nodeType}
          onChange={val => setInputValues(prev => ({ ...prev, nodeType: val }))}
          allowClear
          showSearch
          optionFilterProp="label"
          options={nodeTypeOptions}
        />
        <Select
          placeholder="状态"
          style={{ width: 130 }}
          value={inputValues.status}
          onChange={val => setInputValues(prev => ({ ...prev, status: val }))}
          options={[
            { value: 'all', label: '全部状态' },
            { value: 'synced', label: '已同步' },
            { value: 'unsynced', label: '未同步' },
          ]}
        />
        <Button type="primary" style={{ background: '#0E7490', borderRadius: 99 }} onClick={() => setQueryFilters({ ...inputValues })}>
          查询
        </Button>
        <Button
          style={{ borderRadius: 99 }}
          icon={<ReloadOutlined />}
          onClick={() => { setInputValues(DEFAULT_FILTERS); setQueryFilters(DEFAULT_FILTERS); }}
        >
          重置
        </Button>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          <Divider type="vertical" style={{ height: 24, margin: '0 4px 0 0' }} />
          <Button
            disabled={!selectedGraphNodesCount}
            onClick={onBatchAiReview}
          >
            批量 AI 审核{selectedGraphNodesCount > 0 ? ` (${selectedGraphNodesCount})` : ''}
          </Button>
          <Tooltip title="勾选则只同步所选节点及其关联关系；未勾选按当前筛选同步，无筛选则全量同步到业务库">
            <Button
              type="primary"
              icon={<CloudUploadOutlined />}
              style={{ background: '#0E7490', borderRadius: 99 }}
              loading={bizSyncing}
              disabled={allNodesCount === 0}
              onClick={handleToolbarSync}
            >
              {selectedRowKeysCount > 0 ? `同步 (已选 ${selectedRowKeysCount} 项)` : '同步'}
            </Button>
          </Tooltip>
          <Tooltip title="勾选多个同类型节点（如同一疾病的异名节点）后合并为一个">
            <Button
              icon={<NodeIndexOutlined />}
              style={{ borderRadius: 99 }}
              disabled={selectedRowKeysCount < 2}
              onClick={openMergeModal}
            >
              合并{selectedRowKeysCount >= 2 ? ` (已选 ${selectedRowKeysCount} 项)` : ''}
            </Button>
          </Tooltip>
          {selectedRowKeysCount > 0 && (
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              已选择 <b style={{ color: '#0E7490' }}>{selectedRowKeysCount}</b> 项
            </Typography.Text>
          )}
        </span>
      </Space>
    </div>
  );
}
