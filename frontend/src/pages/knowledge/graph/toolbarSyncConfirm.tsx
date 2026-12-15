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

/** 同步前说明范围，待审项保持原状态。 */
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
    const active = selectedNodes.filter(n => n.status === 'active');
    if (!active.length) {
      message.warning('选中节点尚未生效，请先完成审核');
      return;
    }
    const missingCodeCount = active.filter(isMissingStrictCode).length;
    Modal.confirm({
      title: <Space><CloudUploadOutlined style={{ color: '#0E7490' }} /><span>确认同步已选节点到 CDSS？</span></Space>,
      icon: <ExclamationCircleOutlined style={{ color: '#0E7490' }} />,
      content: (
        <div style={{ marginTop: 8 }}>
          <p>
            已选 {selectedNodes.length} 个节点，其中 <b>{active.length}</b> 个已生效。仅同步已生效且通过校验的节点、关系、依据标准和组合规则。待审项不会自动通过。
          </p>
          {missingCodeCount > 0 && (
            <p style={{ color: '#b45309', fontSize: 13 }}>
              提示：其中 {missingCodeCount} 个疾病节点缺少标准字典码，同步结果里会标出失败明细，其余项照常写入。
            </p>
          )}
        </div>
      ),
      okText: `确认同步 (${active.length} 项)`,
      cancelText: '取消',
      onOk: () => executeSync(active.map((x) => x.id)),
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
            当前筛选共 <b>{filteredTotal}</b> 个节点。仅同步已生效且通过校验的节点、关系、依据标准和组合规则。待审项不会自动通过。
          </p>
        </div>
      ),
      okText: `同步已生效数据`,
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
          message={`全库共 ${allTotal} 个节点，仅同步已生效且通过校验的数据`}
          description="将写入符合条件的节点、关系、依据标准与组合规则。待审项不会自动通过。"
          style={{ marginBottom: 8 }}
        />
      </div>
    ),
    okText: `同步全库已生效数据`,
    cancelText: '取消',
    okButtonProps: { danger: true },
    onOk: () => executeSync(),
  });
}
