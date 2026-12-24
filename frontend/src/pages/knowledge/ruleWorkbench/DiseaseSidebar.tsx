import { CheckCircleFilled, CloudUploadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { Badge, Button, Empty, Input, Popconfirm, Segmented, Spin, Typography } from 'antd';
import { DiseaseBucket } from './shared';
export function DiseaseSidebar(props: {
  loading: boolean;
  syncing: boolean;
  searchText: string;
  setSearchText: (v: string) => void;
  onlyPending: 'all' | 'pending';
  setOnlyPending: (v: 'all' | 'pending') => void;
  diseaseBuckets: DiseaseBucket[];
  filteredBuckets: DiseaseBucket[];
  totalPendingAll: number;
  selectedDiseaseCode: string;
  onSelectDisease: (b: DiseaseBucket) => void;
  onClearLinked: () => void;
  loadAll: () => void;
  handleSync: () => void;
  linkedActive: boolean;
}) {
  const {
    loading,
    syncing,
    searchText,
    setSearchText,
    onlyPending,
    setOnlyPending,
    diseaseBuckets,
    filteredBuckets,
    totalPendingAll,
    selectedDiseaseCode,
    onSelectDisease,
    onClearLinked,
    loadAll,
    handleSync,
    linkedActive,
  } = props;
  return (
    <div
      style={{
        width: 'clamp(196px, 16vw, 232px)',
        flexShrink: 0,
        background: '#fff',
        borderRadius: 8,
        boxShadow: '0 1px 4px rgba(0,0,0,0.05)',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
      }}
    >
      <div style={{ padding: '14px 12px 10px', borderBottom: '1px solid #f0f0f0' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
          <Typography.Text strong style={{ fontSize: 15 }}>
            疾病列表
          </Typography.Text>
          <Button type="text" size="small" icon={<ReloadOutlined />} onClick={() => void loadAll()} title="刷新" />
        </div>
        <Input prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
          allowClear
          placeholder="搜索疾病名称"
          value={searchText}
          onChange={(e) => setSearchText(e.target.value)}
          style={{ marginBottom: 8 }}
        />
        <Segmented
          block
          size="small"
          value={onlyPending}
          onChange={(v) => setOnlyPending(v as 'all' | 'pending')}
          options={[
            { value: 'all', label: `全部 (${diseaseBuckets.length})` },
            { value: 'pending', label: `待审核 (${totalPendingAll})` },
          ]}
        />
      </div>

      <div style={{ flex: 1, overflowY: 'auto', padding: 8 }}>
        <Spin spinning={loading}>
          {filteredBuckets.length === 0 ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无疾病数据" style={{ marginTop: 40 }} />
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              {filteredBuckets.map((b) => {
                const selected = b.diseaseCode === selectedDiseaseCode;
                return (
                  <div
                    key={b.diseaseCode}
                    onClick={() => {
                      if (linkedActive) onClearLinked();
                      onSelectDisease(b);
                    }}
                    style={{
                      padding: '10px 12px',
                      borderRadius: 6,
                      cursor: 'pointer',
                      background: selected ? '#ecfeff' : 'transparent',
                      border: selected ? '1px solid #0e7490' : '1px solid transparent',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 8,
                    }}
                  >
                    <Typography.Text
                      strong={selected}
                      ellipsis={{ tooltip: b.diseaseName }}
                      style={{ color: selected ? '#0e7490' : '#1f2937' }}
                    >
                      {b.diseaseName}
                    </Typography.Text>
                    {b.pendingCount > 0 ? (
                      <Badge count={b.pendingCount} style={{ backgroundColor: '#f59e0b' }} />
                    ) : (
                      <CheckCircleFilled style={{ color: '#16a34a', fontSize: 14, flexShrink: 0 }} />
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </Spin>
      </div>

      <div style={{ padding: 12, borderTop: '1px solid #f0f0f0', background: '#fafafa' }}>
        <Popconfirm
          title="将全库已通过的标准和规则写入 CDSS 业务库？"
          description="真实写入，可能停用已移除的平台数据。运行状态需另行验证。"
          okText="立即同步"
          cancelText="取消"
          onConfirm={() => void handleSync()}
        >
          <Button type="primary" block icon={<CloudUploadOutlined />} loading={syncing}>
            全部同步到 CDSS
          </Button>
        </Popconfirm>
      </div>
    </div>
  );
}
