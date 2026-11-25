import { CloudUploadOutlined, ExclamationCircleOutlined } from '@ant-design/icons';
import { Alert, Modal, Space, message } from 'antd';

interface SyncCandidate {
  id: string;
  label?: string;
  dict_term_code?: string;
  status?: string;
}

const isMissingStrictCode = (n: SyncCandidate) =>
  n.label === 'Disease' && !String(n.dict_term_code || '').trim();

/** 同步到 CDSS 确认：同步即确认，直接同步范围内节点、关系及对应病种的依据标准与组合规则。 */
export function toolbarSyncConfirm({
  selectedNodes,
  filteredTotal,
  hasFilters,
  allTotal,
  executeSync,
  executeSyncFiltered,
}: {
  selectedNodes: SyncCandidate[];
  filteredTotal: number;
  hasFilters: boolean;
  allTotal: number;
  executeSync: (nodeIds?: string[]) => Promise<void> | void;
  executeSyncFiltered: () => Promise<void> | void;
}) {
  if (selectedNodes.length > 0) {
    const missingCodeCount = selectedNodes.filter(isMissingStrictCode).length;
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>确认同步已选节点到 CDSS？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>
            将直接确认并同步已选的 <b>{selectedNodes.length}</b> 个节点、关联关系，以及对应病种的<b>依据标准与组合规则</b>写入业务库。
          </p>
          {missingCodeCount > 0 && (
            <p style={{ color: '#b45309', fontSize: 13 }}>
              提示：其中 {missingCodeCount} 个疾病节点缺少标准字典码，同步结果里会标出失败明细，其余项照常写入。
            </p>
          )}
        </div>
      ),
      okText: `确认同步 (${selectedNodes.length} 项)`,
      cancelText: '取消',
      onOk: () => executeSync(selectedNodes.map((x) => x.id)),
    });
    return;
  }

  if (hasFilters) {
    if (filteredTotal === 0) {
      message.warning('当前筛选结果中没有可同步节点');
      return;
    }
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>确认同步当前筛选节点到 CDSS？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>
            将直接确认并同步当前筛选结果中的 <b>{filteredTotal}</b> 个节点、关联关系，以及对应病种的<b>依据标准与组合规则</b>写入业务库。
          </p>
        </div>
      ),
      okText: `确认同步 (${filteredTotal} 项)`,
      cancelText: '取消',
      onOk: () => executeSyncFiltered(),
    });
    return;
  }

  if (allTotal === 0) {
    message.warning('当前暂无可同步的图谱节点');
    return;
  }
  Modal.confirm({
    title: <Space><CloudUploadOutlined style={{ color: '#D97706' }} /><span>确认全量同步到 CDSS？</span></Space>,
    icon: <ExclamationCircleOutlined style={{ color: '#D97706' }} />,
    content: (
      <div style={{ marginTop: 8 }}>
        <Alert
          type="warning"
          showIcon
          message={`本次将全量确认并同步 ${allTotal} 个节点、关联关系及全部依据标准与组合规则`}
          description="按「标签 + 名称」幂等写入与更新业务库（neo4j_node / neo4j_relationship / KG_STANDARDS / KG_RULES）。"
          style={{ marginBottom: 8 }}
        />
      </div>
    ),
    okText: `确认全量同步 (${allTotal} 项)`,
    cancelText: '取消',
    okButtonProps: { danger: true },
    onOk: () => executeSync(),
  });
}
