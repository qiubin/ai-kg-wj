import { CloudUploadOutlined, ExclamationCircleOutlined } from '@ant-design/icons';
import { Alert, Modal, Space, message } from 'antd';

// Toolbar "同步" button handler：按勾选 / 筛选 / 全量三档弹确认。
export function toolbarSyncConfirm({
  selectedRowKeys,
  filteredAllNodes,
  allNodes,
  executeSync,
}: {
  selectedRowKeys: React.Key[];
  filteredAllNodes: { id: string }[];
  allNodes: { id: string }[];
  executeSync: (nodeIds?: string[]) => void;
}) {
  if (selectedRowKeys.length > 0) {
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【批量同步】确认同步勾选图谱节点？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>您已勾选 <b>{selectedRowKeys.length}</b> 个图谱节点。</p>
          <p style={{ color: '#64748B', fontSize: 13 }}>将同步所选节点及其关联关系与端点节点写入业务库（<code>zycdss.neo4j_node / neo4j_relationship</code>）。</p>
        </div>
      ),
      okText: `确认同步 (${selectedRowKeys.length} 项)`,
      cancelText: '取消',
      okButtonProps: { style: { background: '#0E7490' } },
      onOk: () => executeSync(selectedRowKeys as string[]),
    });
  } else if (filteredAllNodes.length < allNodes.length && filteredAllNodes.length > 0) {
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>【条件筛选同步】确认同步当前筛选图谱节点？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>当前未勾选特定节点，将同步当前筛选匹配的 <b>{filteredAllNodes.length}</b> 个节点及其关联数据。</p>
          <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.neo4j_node / zycdss.neo4j_relationship</code></p>
        </div>
      ),
      okText: `确认同步筛选 (${filteredAllNodes.length} 项)`,
      cancelText: '取消',
      okButtonProps: { style: { background: '#0E7490' } },
      onOk: () => executeSync(filteredAllNodes.map(x => x.id)),
    });
  } else {
    if (allNodes.length === 0) {
      message.warning('当前暂无图谱节点可供同步');
      return;
    }
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#D97706' }} /><span>【全量同步提醒】确定全量同步所有图谱数据？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#D97706' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <Alert
            type="warning"
            showIcon
            message="注意：您正在触发图谱全量同步"
            description={`本次将全量同步全部 ${allNodes.length} 个节点及图谱关系到业务库。按 标签+名称 幂等写入与更新。`}
            style={{ marginBottom: 12 }}
          />
          <p style={{ color: '#64748B', fontSize: 13 }}>目标表：<code>zycdss.neo4j_node / zycdss.neo4j_relationship</code></p>
        </div>
      ),
      okText: `确认执行全量同步 (${allNodes.length} 个节点)`,
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: () => executeSync(),
    });
  }
}
