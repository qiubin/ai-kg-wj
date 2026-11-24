import { CloudUploadOutlined, ExclamationCircleOutlined } from '@ant-design/icons';
import { Alert, Modal, Space, message } from 'antd';

interface SyncCandidate {
  id: string;
  status?: string;
}

/** 同步到 CDSS 确认：仅同步已放行（active）节点，自动跳过待处理项并明确提示数量。 */
export function toolbarSyncConfirm({
  selectedRowKeys,
  filteredNodes,
  allNodes,
  executeSync,
}: {
  selectedRowKeys: React.Key[];
  filteredNodes: SyncCandidate[];
  allNodes: SyncCandidate[];
  executeSync: (nodeIds?: string[]) => void;
}) {
  const isActive = (n: SyncCandidate) => n.status !== 'pending';
  const activeAll = allNodes.filter(isActive);

  if (selectedRowKeys.length > 0) {
    const picked = allNodes.filter((n) => selectedRowKeys.includes(n.id));
    const activePicked = picked.filter(isActive);
    const pendingSkipped = picked.length - activePicked.length;
    if (activePicked.length === 0) {
      message.warning('所选节点均为「待处理」状态，请先编辑补码并放行后再同步到 CDSS');
      return;
    }
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>确认同步已选节点到 CDSS？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>将同步已选的 <b>{activePicked.length}</b> 个可同步节点及其关联关系写入业务库（<code>zycdss.neo4j_node / neo4j_relationship</code>）。</p>
          {pendingSkipped > 0 && (
            <p style={{ color: '#b45309', fontSize: 13 }}>
              另有 {pendingSkipped} 条「待处理」节点将自动跳过，需先补码并放行。
            </p>
          )}
        </div>
      ),
      okText: `确认同步 (${activePicked.length} 项)`,
      cancelText: '取消',
      onOk: () => executeSync(activePicked.map((x) => x.id)),
    });
    return;
  }

  const activeFiltered = filteredNodes.filter(isActive);
  const pendingFiltered = filteredNodes.length - activeFiltered.length;

  if (filteredNodes.length < allNodes.length) {
    if (activeFiltered.length === 0) {
      message.warning('当前筛选结果中没有可同步节点（均为「待处理」状态）');
      return;
    }
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>确认同步当前筛选节点到 CDSS？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>将同步当前筛选结果中的 <b>{activeFiltered.length}</b> 个可同步节点及其关联关系写入业务库。</p>
          {pendingFiltered > 0 && (
            <p style={{ color: '#b45309', fontSize: 13 }}>
              范围内另有 {pendingFiltered} 条「待处理」节点暂不参与同步。
            </p>
          )}
        </div>
      ),
      okText: `确认同步 (${activeFiltered.length} 项)`,
      cancelText: '取消',
      onOk: () => executeSync(activeFiltered.map((x) => x.id)),
    });
    return;
  }

  if (activeAll.length === 0) {
    message.warning('当前暂无可同步的图谱节点');
    return;
  }
  const pendingAll = allNodes.length - activeAll.length;
  Modal.confirm({
    title: <Space><CloudUploadOutlined style={{ color: '#D97706' }} /><span>确认全量同步到 CDSS？</span></Space>,
    icon: <ExclamationCircleOutlined style={{ color: '#D97706' }} />,
    content: (
      <div style={{ marginTop: 8 }}>
        <Alert
          type="warning"
          showIcon
          message={`本次将全量同步 ${activeAll.length} 个已放行节点及关联关系`}
          description={
            pendingAll > 0
              ? `按「标签 + 名称」幂等写入业务库；另有 ${pendingAll} 条「待处理」节点暂不参与同步。`
              : '按「标签 + 名称」幂等写入与更新业务库（zycdss.neo4j_node / neo4j_relationship）。'
          }
          style={{ marginBottom: 8 }}
        />
      </div>
    ),
    okText: `确认全量同步 (${activeAll.length} 项)`,
    cancelText: '取消',
    okButtonProps: { danger: true },
    onOk: () => executeSync(),
  });
}
