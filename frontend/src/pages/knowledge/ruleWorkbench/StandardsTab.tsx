import { Alert, Input, Typography, type TableColumnType } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { QueryBar, useQueryDraft } from '../../../components/QueryBar';
import { SeqTable } from '../../../components/SeqTable';
import { BasisStandard } from '../../../api/knowledge';
import { DiseaseBucket, filterBasisStandards } from './shared';

const DEFAULT_QUERY = { keyword: '' };

export function StandardsTab(props: {
  currentDisease: DiseaseBucket;
  stdColumns: TableColumnType<BasisStandard>[];
}) {
  const { currentDisease, stdColumns } = props;
  const [applied, setApplied] = useState(DEFAULT_QUERY);
  const [page, setPage] = useState(1);

  useEffect(() => {
    setApplied(DEFAULT_QUERY);
    setPage(1);
  }, [currentDisease.diseaseCode]);

  const query = useQueryDraft(applied, DEFAULT_QUERY, (next) => {
    setApplied(next);
    setPage(1);
  });

  const filteredStandards = useMemo(
    () =>
      filterBasisStandards(currentDisease.standards, {
        keyword: applied.keyword,
        nameOnly: true,
      }),
    [currentDisease.standards, applied.keyword],
  );

  const hasFilters = Boolean(applied.keyword.trim());

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '10px 14px', gap: 10, overflow: 'auto' }}>
      <Alert
        type="info"
        showIcon
        style={{ padding: '6px 12px' }}
        title="说明：检验项已在抽取时自动提供常规参考正常区间供审核与模拟参考；实际在医院线上运行时，CDSS 会优先使用患者化验单自带的本院参考区间进行比对。"
      />

      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 10,
          padding: '8px 12px',
          borderRadius: 6,
          background: '#f8fafc',
          border: '1px solid #e2e8f0',
        }}
      >
        <QueryBar {...query.bar}>
          <Input
            allowClear
            placeholder="请输入指标名称"
            style={{ width: 240 }}
            value={query.draft.keyword}
            onChange={(e) => query.update({ keyword: e.target.value })}
          />
        </QueryBar>
        <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 'auto' }}>
          {hasFilters
            ? `筛选结果 ${filteredStandards.length} / ${currentDisease.standards.length} 条`
            : `共 ${currentDisease.standards.length} 条`}
        </Typography.Text>
      </div>

      <div style={{ flex: 1, minHeight: 240 }}>
        <SeqTable
          className="fill-table"
          rowKey="id"
          size="middle"
          columns={stdColumns}
          dataSource={filteredStandards}
          scroll={{ x: 760, y: 1 }}
          pagination={{
            current: page,
            pageSize: DEFAULT_TABLE_PAGE_SIZE,
            showSizeChanger: false,
            onChange: (nextPage) => setPage(nextPage),
          }}
        />
      </div>
    </div>
  );
}
