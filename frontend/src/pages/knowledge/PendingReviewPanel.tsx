import { DownOutlined, ReloadOutlined } from '@ant-design/icons';
import { Badge, Button, Card, Dropdown, Modal, Segmented, Select, Space, Table, Tag, Tooltip, Typography, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { aiReviewPending, kgReviewBatch, listKgPending, type AiVerdictRow } from '../../api/knowledge';
import { tableDetailColumn } from '../../components/TableDetails';
import { NodeAiReviewDialog } from './NodeAiReview';

const VERDICT_META: Record<string, { color: string; label: string }> = {
  approve: { color: 'green', label: '建议通过' },
  reject: { color: 'red', label: '建议拒绝' },
  uncertain: { color: 'orange', label: '存疑' },
};

function verdictTag(row: AiVerdictRow) {
  const meta = row.ai_verdict ? VERDICT_META[row.ai_verdict] : undefined;
  if (!meta) return <Tag bordered={false}>未预审</Tag>;
  const confidence = row.ai_confidence != null ? ` · ${(row.ai_confidence * 100).toFixed(0)}%` : '';
  return (
    <Tooltip title={row.ai_reason || '（无理由）'} placement="left">
      <Tag color={meta.color} bordered={false}>{meta.label}{confidence}</Tag>
    </Tooltip>
  );
}

/** 图谱待审核区：pending 节点/关系 + AI 预审建议 + 一键采纳。 */
export function PendingReviewPanel({
  docs,
  initialDocId,
  onChanged,
}: {
  docs: { id: string; filename: string }[];
  initialDocId?: string;
  onChanged: () => void;
}) {
  const [data, setData] = useState<{ nodes: AiVerdictRow[]; relationships: AiVerdictRow[] }>({ nodes: [], relationships: [] });
  const [docId, setDocId] = useState(initialDocId);
  const [verdictFilter, setVerdictFilter] = useState<string>('all');
  const [loading, setLoading] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [reviewedNode, setReviewedNode] = useState<AiVerdictRow>();

  const load = useCallback(() => {
    setLoading(true);
    listKgPending(docId)
      .then(setData)
      .catch(() => message.error('待审核数据读取失败'))
      .finally(() => setLoading(false));
  }, [docId]);

  useEffect(() => { load(); }, [load]);

  const filterRows = (rows: AiVerdictRow[]) =>
    verdictFilter === 'all' ? rows : rows.filter((r) => (r.ai_verdict || 'none') === verdictFilter);

  const runAiReview = async () => {
    if (!docId) { message.warning('AI 预审按文档执行，请先选择源文档'); return; }
    setReviewing(true);
    try {
      const stats = await aiReviewPending(docId);
      message.success(`AI 预审完成：节点 ${stats.reviewed_nodes}/${stats.pending_nodes}，关系 ${stats.reviewed_relationships}/${stats.pending_relationships}`);
      load();
    } catch (err) {
      message.error(err instanceof Error ? err.message : 'AI 预审失败');
    } finally {
      setReviewing(false);
    }
  };

  const apply = (action: 'approve' | 'reject', verdict: 'approve' | 'reject') => {
    const verb = action === 'approve' ? '通过' : '拒绝';
    Modal.confirm({
      title: `确认采纳 AI 建议「${VERDICT_META[verdict].label}」并${verb}？`,
      content: `将处理所选文档中 AI ${VERDICT_META[verdict].label}的待审核节点和关系。`,
      okText: `全部${verb}`,
      onOk: async () => {
        const result = await kgReviewBatch({ action, doc_id: docId, only_ai_verdict: verdict });
        message.success(`已${verb}：节点 ${result.nodes}，关系 ${result.relationships}`);
        load();
        onChanged();
      },
    });
  };

  const nodeColumns = [
    { title: '实体', dataIndex: 'name', ellipsis: true, render: (v: string, r: AiVerdictRow) => <Typography.Text strong>{v}</Typography.Text> },
    { title: '类别', dataIndex: 'label', width: 110 },
    { title: '字典码', dataIndex: 'dict_term_code', width: 130, ellipsis: true, render: (v: string | null) => v ? <Typography.Text code style={{ fontSize: 12 }}>{v}</Typography.Text> : <Typography.Text type="secondary">无</Typography.Text> },
    { title: 'AI 建议', width: 140, render: (_: unknown, r: AiVerdictRow) => verdictTag(r) },
  ];

  const relColumns = [
    { title: '关系', dataIndex: 'relation_type', width: 180, ellipsis: true },
    { title: '起点', dataIndex: 'start_node_name', width: 140, ellipsis: true },
    { title: '终点', dataIndex: 'end_node_name', ellipsis: true },
    { title: 'AI 建议', width: 140, render: (_: unknown, r: AiVerdictRow) => verdictTag(r) },
  ];

  return (
    <Card size="small">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
        <Space wrap>
          <Select
            placeholder="源文档（全部待审）"
            style={{ width: 240 }}
            value={docId}
            onChange={setDocId}
            allowClear
            showSearch
            optionFilterProp="label"
            options={docs.map((d) => ({ value: d.id, label: d.filename }))}
          />
          <Segmented
            value={verdictFilter}
            onChange={(v) => setVerdictFilter(String(v))}
            options={[
              { value: 'all', label: `全部 ${data.nodes.length + data.relationships.length}` },
              { value: 'uncertain', label: '存疑' },
              { value: 'approve', label: '建议通过' },
              { value: 'reject', label: '建议拒绝' },
              { value: 'none', label: '未预审' },
            ]}
          />
        </Space>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={load} loading={loading}>刷新</Button>
          <Button type="primary" disabled={!docId} loading={reviewing} onClick={runAiReview}>按文档 AI 预审</Button>
          <Dropdown menu={{
            items: [
              { key: 'approve', label: '采纳建议通过' },
              { key: 'reject', label: '采纳建议拒绝', danger: true },
            ],
            onClick: ({ key }) => key === 'approve' ? apply('approve', 'approve') : apply('reject', 'reject'),
          }} disabled={!docId || reviewing || loading} trigger={['click']}>
            <Button disabled={!docId || reviewing || loading}>批量处理 <DownOutlined /></Button>
          </Dropdown>
        </Space>
      </div>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        待审节点 <Badge count={data.nodes.length} color="#0E7490" overflowCount={9999} /> · 待审关系 <Badge count={data.relationships.length} color="#6366F1" overflowCount={9999} />
      </Typography.Text>
      <Table
        size="small"
        rowKey="id"
        style={{ marginTop: 8 }}
        dataSource={filterRows(data.nodes)}
        loading={loading}
        pagination={{ pageSize: 10, showSizeChanger: false }}
        columns={[...nodeColumns, tableDetailColumn<AiVerdictRow>({
          label: '属性',
          title: row => `属性 · ${row.name || '待审节点'}`,
          available: r => {
            const properties = r.properties_json?.trim();
            return Boolean(properties && properties !== '{}');
          },
          content: r => (
            <Typography.Text style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
              {r.properties_json}
            </Typography.Text>
          ),
        }), {
          title: '操作',
          width: 108,
          render: (_, row) => (
            <Button type="link" size="small" onClick={() => setReviewedNode(row)}>
              AI 审核
            </Button>
          ),
        }]}
      />
      <Typography.Text strong style={{ display: 'block', margin: '12px 0 8px' }}>待审关系</Typography.Text>
      <Table
        size="small"
        rowKey="id"
        columns={relColumns}
        dataSource={filterRows(data.relationships)}
        loading={loading}
        pagination={{ pageSize: 10, showSizeChanger: false }}
      />
      <NodeAiReviewDialog scope={reviewedNode ? { nodes: [reviewedNode] } : undefined} onClose={() => setReviewedNode(undefined)} />
    </Card>
  );
}
