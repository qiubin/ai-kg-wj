import { CloudUploadOutlined, NodeIndexOutlined } from '@ant-design/icons';
import { Alert, Button, Form, Input, Modal, Select, Space, Typography } from 'antd';
import type { FormInstance } from 'antd';
import { useEffect } from 'react';
import type { GraphSyncResult, KgNodeRelationshipItem } from '../../../api/knowledge';
import type { RelationPropertyDefinition } from '../../../utils/graphRelationProperties';
import { extractIssueTags, RelationPropertyFields, relationPropertyValues, type MergeNodeRow } from './constants';
import { extractRelationEvidence } from './relatedNodes';

export function EditRelationModal({
  editingRelation,
  editingRelationFields,
  setEditingRelId,
  handleUpdateRelationship,
  editRelForm,
  savingRelationship,
  openSourceView,
}: {
  editingRelation: KgNodeRelationshipItem | undefined;
  editingRelationFields: RelationPropertyDefinition[];
  setEditingRelId: (id: string | null) => void;
  handleUpdateRelationship: (relation: { id: string; properties?: Record<string, unknown> }, fields: RelationPropertyDefinition[]) => void;
  editRelForm: FormInstance;
  savingRelationship: boolean;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}) {
  const editingId = editingRelation?.id;
  useEffect(() => {
    if (!editingRelation) return;
    editRelForm.resetFields();
    const storedName = editingRelation.relation_name?.trim();
    const customName = storedName !== editingRelation.relation_type ? storedName : undefined;
    editRelForm.setFieldsValue({
      relation_name: customName || editingRelation.relation_display_name || editingRelation.relation_type || '',
      properties: relationPropertyValues(editingRelationFields, editingRelation.properties),
    });
    // 仅在切换要编辑的关系 ID 时重填表单，避免父组件重渲染清空用户输入
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editingId]);
  const evidence = editingRelation && extractRelationEvidence({
    ...editingRelation,
    relation_name: editingRelation.relation_display_name,
  });
  const issueTags = extractIssueTags(editingRelation?.issue_flags);

  return (
    <Modal
      title="编辑关系与属性"
      open={Boolean(editingRelation)}
      zIndex={1200}
      width={560}
      destroyOnClose
      onCancel={() => { if (!savingRelationship) setEditingRelId(null); }}
      onOk={() => editingRelation && handleUpdateRelationship(editingRelation, editingRelationFields)}
      confirmLoading={savingRelationship}
      okText={editingRelation?.status === 'pending' ? '保存并确认' : '保存'}
      cancelText="取消"
    >
      {editingRelation && (
        <div
          style={{
            marginBottom: 14,
            padding: '8px 12px',
            borderRadius: 8,
            background: '#F8FAFC',
            border: '1px solid #E2E8F0',
            fontSize: 13,
            color: '#334155',
          }}
        >
          <b>{editingRelation.start_node_name || '起点'}</b>
          <span style={{ color: '#0891B2', margin: '0 6px' }}>
            — {editingRelation.relation_display_name || editingRelation.relation_name || editingRelation.relation_type} →
          </span>
          <b>{editingRelation.end_node_name || '终点'}</b>
        </div>
      )}
      {issueTags.length > 0 && (
        <Alert type="warning" showIcon title={issueTags.map((tag) => tag.label).join('、')} style={{ marginBottom: 12 }} />
      )}
      {evidence && (
        <Alert
          type="info"
          title={editingRelation?.doc_title || '原文依据'}
          description={evidence.quote}
          style={{ marginBottom: 12 }}
          action={<Button type="link" size="small" onClick={() => openSourceView(
            evidence.docId, evidence.chunkIndex, evidence.quote, evidence.page, evidence.section,
          )}>定位原文</Button>}
        />
      )}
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
      zIndex={1200}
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
                {((bizSyncResult.auto_approved_nodes || 0) > 0 || (bizSyncResult.auto_approved_relationships || 0) > 0) && (
                  <div style={{ marginTop: 4 }}>
                    本次自动确认：{bizSyncResult.auto_approved_nodes || 0} 个节点 / {bizSyncResult.auto_approved_relationships || 0} 条关系
                  </div>
                )}
                {bizSyncResult.standards_sync && (
                  <div style={{ marginTop: 4 }}>
                    依据标准（KG_STANDARDS）：共 {bizSyncResult.standards_sync.total} 条（新增 {bizSyncResult.standards_sync.inserted} / 更新 {bizSyncResult.standards_sync.updated}
                    {bizSyncResult.standards_sync.skipped_locked ? ` / 业务已改跳过 ${bizSyncResult.standards_sync.skipped_locked}` : ''}
                    {bizSyncResult.standards_sync.invalidated ? ` / 失效 ${bizSyncResult.standards_sync.invalidated}` : ''}）
                  </div>
                )}
                {bizSyncResult.rules_sync && (
                  <div style={{ marginTop: 4 }}>
                    组合规则（KG_RULES）：共 {bizSyncResult.rules_sync.total} 条（新增 {bizSyncResult.rules_sync.inserted} / 更新 {bizSyncResult.rules_sync.updated}
                    {bizSyncResult.rules_sync.skipped_locked ? ` / 业务已改跳过 ${bizSyncResult.rules_sync.skipped_locked}` : ''}
                    {typeof bizSyncResult.rules_sync.leaves === 'number' ? ` / 叶子 ${bizSyncResult.rules_sync.leaves}` : ''}）
                  </div>
                )}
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
          {((bizSyncResult.standards_sync?.failed?.length || 0) > 0 || (bizSyncResult.rules_sync?.failed?.length || 0) > 0) && (
            <div style={{ marginTop: 10, maxHeight: 160, overflowY: 'auto' }}>
              {(bizSyncResult.standards_sync?.failed || []).map((f, i) => (
                <div key={`std-${i}`} style={{ fontSize: 12, marginBottom: 4 }}>
                  <Typography.Text type="danger">[依据标准 {f.item || f.id || ''}]</Typography.Text>：{f.reason}
                </div>
              ))}
              {(bizSyncResult.rules_sync?.failed || []).map((f, i) => (
                <div key={`rule-${i}`} style={{ fontSize: 12, marginBottom: 4 }}>
                  <Typography.Text type="danger">[组合规则 {f.disease || f.id || ''}]</Typography.Text>：{f.reason}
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
