import { CheckOutlined } from '@ant-design/icons';
import { Alert, Button, message, type TableColumnType } from 'antd';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { SeqTable } from '../../../components/SeqTable';
import { BasisStandard, batchApproveBasisStandards } from '../../../api/knowledge';
import { DiseaseBucket } from './shared';

export function StandardsTab(props: {
  currentDisease: DiseaseBucket;
  stdColumns: TableColumnType<BasisStandard>[];
  pendingStdCount: number;
  loadAll: () => Promise<void>;
}) {
  const { currentDisease, stdColumns, pendingStdCount, loadAll } = props;
  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '14px 20px', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
        <Alert
          type="info"
          showIcon
          style={{ flex: 1, padding: '6px 12px' }}
          title="说明：检验项已在抽取时自动提供常规参考正常区间供审核与模拟参考；实际在医院线上运行时，CDSS 会优先使用患者化验单自带的本院参考区间进行比对。"
        />
        {pendingStdCount > 0 && (
          <Button
            type="primary"
            icon={<CheckOutlined />}
            onClick={async () => {
              const res = await batchApproveBasisStandards({ disease_code: currentDisease.diseaseCode });
              message.success(`已全部通过（共 ${res.approved} 条）`);
              void loadAll();
            }}
          >
            一键全部通过 ({pendingStdCount})
          </Button>
        )}
      </div>

      <div style={{ flex: 1, minHeight: 0 }}>
        <SeqTable
          className="fill-table"
          rowKey="id"
          size="middle"
          columns={stdColumns}
          dataSource={currentDisease.standards}
          scroll={{ y: 1 }}
          pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false }}
        />
      </div>
    </div>
  );
}
