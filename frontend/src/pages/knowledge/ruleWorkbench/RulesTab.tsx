import { CheckOutlined } from '@ant-design/icons';
import { Alert, Button, Empty, Table, message } from 'antd';
import type { TableColumnType } from 'antd';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { GeneratedRule, approveGeneratedRule } from '../../../api/knowledge';
import { DiseaseBucket } from './shared';

export function RulesTab(props: {
  currentDisease: DiseaseBucket;
  ruleColumns: TableColumnType<GeneratedRule>[];
  pendingRuleCount: number;
  loadAll: () => Promise<void>;
  setActiveTab: (t: 'rules' | 'standards') => void;
}) {
  const { currentDisease, ruleColumns, pendingRuleCount, loadAll, setActiveTab } = props;
  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', padding: '14px 20px', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
        <Alert
          type="info"
          showIcon
          style={{ flex: 1, padding: '6px 12px' }}
          title="组合规则由系统根据「单项指标标准」自动挑选生成：满足组合时在 CDSS 中优先提示该疑似疾病。点击右侧「详情」可查看可视化逻辑图与模拟测试。"
        />
        {pendingRuleCount > 0 && (
          <Button
            type="primary"
            icon={<CheckOutlined />}
            onClick={async () => {
              for (const r of currentDisease.rules) {
                if (r.status === 'pending' || r.status === 'stale') {
                  await approveGeneratedRule(r.id);
                }
              }
              message.success('本疾病待审组合规则已全部通过');
              void loadAll();
            }}
          >
            一键全部通过 ({pendingRuleCount})
          </Button>
        )}
      </div>

      {currentDisease.rules.length === 0 ? (
        <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Empty description="该疾病暂无多指标组合规则，仅使用「单项指标标准」独立判断">
            <Button type="primary" onClick={() => setActiveTab('standards')}>
              查看 {currentDisease.standards.length} 条单项指标标准
            </Button>
          </Empty>
        </div>
      ) : (
        <div style={{ flex: 1, minHeight: 0 }}>
          <Table
            className="fill-table"
            rowKey="id"
            size="middle"
            columns={ruleColumns}
            dataSource={currentDisease.rules}
            scroll={{ y: 1 }}
            pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false }}
          />
        </div>
      )}
    </div>
  );
}
