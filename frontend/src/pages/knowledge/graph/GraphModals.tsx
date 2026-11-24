import { CloudUploadOutlined, NodeIndexOutlined } from '@ant-design/icons';
import { Alert, Button, Form, Input, Modal, Select, Space, Typography } from 'antd';
import type { FormInstance } from 'antd';
import type { GraphSyncResult } from '../../../api/knowledge';
import type { RelationPropertyDefinition } from '../../../utils/graphRelationProperties';
import { RelationPropertyFields, type GraphRelationDefinition, type MergeNodeRow } from './constants';

export function NewRelationPropertiesModal({
  newRelPropertiesOpen,
  setNewRelPropertiesOpen,
  newRelPropertiesForm,
  newRelForm,
  newRelDefinition,
}: {
  newRelPropertiesOpen: boolean;
  setNewRelPropertiesOpen: (open: boolean) => void;
  newRelPropertiesForm: FormInstance;
  newRelForm: FormInstance;
  newRelDefinition: GraphRelationDefinition | undefined;
}) {
  return (
    <Modal
      title="关系属性"
      open={newRelPropertiesOpen}
      forceRender
      onCancel={() => setNewRelPropertiesOpen(false)}
      onOk={() => {
        newRelForm.setFieldValue('properties', newRelPropertiesForm.getFieldValue('properties') || {});
        setNewRelPropertiesOpen(false);
      }}
      okText="确定"
      cancelText="取消"
    >
      <Form form={newRelPropertiesForm} layout="vertical">
        <RelationPropertyFields fields={newRelDefinition?.properties || []} />
      </Form>
    </Modal>
  );
}

export function EditRelationModal({
  editingRelation,
  editingRelationFields,
  setEditingRelId,
  handleUpdateRelationship,
  editRelForm,
  savingRelationship,
}: {
  editingRelation: { id: string; properties?: Record<string, unknown> } | undefined;
  editingRelationFields: RelationPropertyDefinition[];
  setEditingRelId: (id: string | null) => void;
  handleUpdateRelationship: (relation: { id: string; properties?: Record<string, unknown> }, fields: RelationPropertyDefinition[]) => void;
  editRelForm: FormInstance;
  savingRelationship: boolean;
}) {
  return (
    <Modal
      title={editingRelationFields.length ? '关系属性' : '编辑关系'}
      open={Boolean(editingRelation)}
      forceRender
      onCancel={() => setEditingRelId(null)}
      onOk={() => editingRelation && handleUpdateRelationship(editingRelation, editingRelationFields)}
      confirmLoading={savingRelationship}
      okText="保存"
      cancelText="取消"
    >
      <Form form={editRelForm} layout="vertical">
        <Form.Item name="relation_name" label="关系名称" rules={[{ required: true, whitespace: true, message: '请输入关系名称' }]}>
          <Input />
        </Form.Item>
        {editingRelation && <RelationPropertyFields fields={editingRelationFields} />}
      </Form>
    </Modal>
  );
}

export function SyncResultModal({ bizSyncResult, setBizSyncResult }: {
  bizSyncResult: GraphSyncResult | null;
  setBizSyncResult: (result: GraphSyncResult | null) => void;
}) {
  return (
    <Modal
      open={!!bizSyncResult}
      title={<Space><CloudUploadOutlined style={{ color: '#0E7490' }} />图谱同步结果</Space>}
      footer={<Button onClick={() => setBizSyncResult(null)}>知道了</Button>}
      onCancel={() => setBizSyncResult(null)}
      width={620}
    >
      {bizSyncResult && (
        <div>
          <Alert
            type={bizSyncResult.failed.length > 0 ? 'warning' : 'success'}
            showIcon
            message={bizSyncResult.message}
            description={
              <div>
                <div>目标表：{bizSyncResult.target}｜批次：{bizSyncResult.batch_id || '-'}</div>
                <div>
                  节点 {bizSyncResult.total_nodes}（新增 {bizSyncResult.inserted_nodes} / 更新 {bizSyncResult.updated_nodes}）｜
                  关系 {bizSyncResult.total_relationships}（新增 {bizSyncResult.inserted_relationships} / 更新 {bizSyncResult.updated_relationships}）｜
                  失败 {bizSyncResult.failed.length}
                </div>
                {bizSyncResult.term_center_refreshed === true && (
                  <div style={{ marginTop: 4 }}>CDSS 术语中心快照：已自动刷新</div>
                )}
              </div>
            }
          />
          {bizSyncResult.term_center_refreshed === false && (
            <Alert
              style={{ marginTop: 10 }}
              type="warning"
              showIcon
              message="CDSS 术语中心快照自动刷新失败"
              description="图谱数据已写入业务库，但自动触发术语快照刷新失败，请稍后在 CDSS 侧手动刷新快照。"
            />
          )}
          {bizSyncResult.failed.length > 0 && (
            <div style={{ marginTop: 12, maxHeight: 200, overflowY: 'auto' }}>
              {bizSyncResult.failed.map((f, i) => (
                <div key={i} style={{ fontSize: 12, marginBottom: 4 }}>
                  <Typography.Text type="danger">[{f.name || f.id}]</Typography.Text>：{f.reason}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}

export function MergeNodesModal({
  mergeCandidates,
  setMergeCandidates,
  mergeTargetId,
  setMergeTargetId,
  mergeAlsoSynonym,
  setMergeAlsoSynonym,
  handleMergeNodes,
  merging,
}: {
  mergeCandidates: MergeNodeRow[];
  setMergeCandidates: (candidates: MergeNodeRow[]) => void;
  mergeTargetId: string;
  setMergeTargetId: (id: string) => void;
  mergeAlsoSynonym: boolean;
  setMergeAlsoSynonym: (value: boolean) => void;
  handleMergeNodes: () => void;
  merging: boolean;
}) {
  return (
    <Modal
      open={mergeCandidates.length >= 2}
      title={<Space><NodeIndexOutlined style={{ color: '#0E7490' }} />合并 {mergeCandidates.length} 个节点</Space>}
      onCancel={() => setMergeCandidates([])}
      onOk={handleMergeNodes}
      okText="合并"
      cancelText="取消"
      okButtonProps={{ disabled: !mergeTargetId, loading: merging }}
      width={560}
    >
      {mergeCandidates.length >= 2 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <Alert
            type="info"
            showIcon
            message={`已勾选 ${mergeCandidates.length} 个同类型节点，选择主名称（保留者），其余并入`}
            description="被并入节点的关系全部迁移到主名称节点（重复边去重、自环删除），属性按主名称空缺补齐；被并入节点保留合并溯源标记。"
          />
          <Select
            showSearch
            placeholder="选择主名称节点（其余并入它）"
            value={mergeTargetId || undefined}
            onChange={setMergeTargetId}
            optionFilterProp="label"
            options={mergeCandidates.map(n => ({
              value: n.id,
              label: `${n.name}（${n.label}）`,
            }))}
          />
          <div style={{ fontSize: 12, color: '#64748B' }}>
            待合并：{mergeCandidates.filter(n => n.id !== mergeTargetId).map(n => n.name).join('、')}
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: '#334155' }}>
            <input
              type="checkbox"
              checked={mergeAlsoSynonym}
              onChange={e => setMergeAlsoSynonym(e.target.checked)}
            />
            把被并入的名称记入字典同义词（主名称有标准编码时生效，下一篇文档自动归并）
          </label>
        </div>
      )}
    </Modal>
  );
}
