import { BookOutlined, DownOutlined, ReloadOutlined } from '@ant-design/icons';
import {
  Badge,
  Button,
  Card,
  Dropdown,
  Form,
  Input,
  Modal,
  Radio,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useState } from 'react';
import {
  aiReviewPending,
  getAiReviewStats,
  kgAiAdoptRollback,
  kgReviewBatch,
  listExamBasisTerms,
  listKgPending,
  resolveExamBasisNode,
  type AiReviewStats,
  type AiVerdictRow,
  type ExamBasisTerm,
} from '../../api/knowledge';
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

function parseQualityFlags(raw: AiVerdictRow['quality_flags']): string[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.map(String);
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.map(String) : [];
  } catch {
    return [];
  }
}

/** 图谱待审核区：pending 节点/关系 + AI 预审建议 + 一键采纳 + 检查依据一键补字典。 */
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
  const [pendingMeta, setPendingMeta] = useState<{ hasMore?: boolean; total?: number }>({});
  const [stats, setStats] = useState<AiReviewStats | null>(null);
  const [docId, setDocId] = useState(initialDocId);
  const [verdictFilter, setVerdictFilter] = useState<string>('all');
  const [loading, setLoading] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [reviewedNode, setReviewedNode] = useState<AiVerdictRow>();

  // 一键补 ExamBasis 字典弹窗状态
  const [resolveNode, setResolveNode] = useState<AiVerdictRow>();
  const [resolveMode, setResolveMode] = useState<'new' | 'alias'>('new');
  const [resolveSubmitting, setResolveSubmitting] = useState(false);
  const [examTerms, setExamTerms] = useState<ExamBasisTerm[]>([]);
  const [examTermsLoading, setExamTermsLoading] = useState(false);
  const [resolveForm] = Form.useForm();

  const load = useCallback(() => {
    setLoading(true);
    Promise.all([
      listKgPending(docId),
      getAiReviewStats(docId).catch(() => null),
    ])
      .then(([res, reviewStats]) => {
        setData(res);
        setStats(reviewStats);
        // 防御式读取：后端截断返回 has_more/total_nodes/total_rels 时提示，字段缺失则不显示（兼容旧响应）
        const hasMore = Boolean(res.has_more);
        const totalNodes = Number(res.total_nodes);
        const totalRels = Number(res.total_rels);
        const parts = [totalNodes, totalRels].filter((n) => Number.isFinite(n) && n >= 0);
        setPendingMeta(hasMore && parts.length === 2 && parts[0] + parts[1] > 0
          ? { hasMore, total: parts[0] + parts[1] }
          : {});
      })
      .catch(() => message.error('待审核数据读取失败'))
      .finally(() => setLoading(false));
  }, [docId]);

  useEffect(() => { load(); }, [load]);

  const filterRows = (rows: AiVerdictRow[]) =>
    verdictFilter === 'all' ? rows : rows.filter((r) => (r.ai_verdict || 'none') === verdictFilter);

  const runAiReview = async (reviewAll = true) => {
    if (!docId) { message.warning('AI 预审按文档执行，请先选择源文档'); return; }
    setReviewing(true);
    try {
      const res = await aiReviewPending(docId, { reviewAll, onlyUnreviewed: reviewAll });
      const remTotal = (res.remaining_nodes ?? 0) + (res.remaining_relationships ?? 0);
      const roundText = res.rounds && res.rounds > 1 ? `（共 ${res.rounds} 轮）` : '';
      const remText = remTotal > 0 ? `，剩余未预审 ${remTotal} 条` : '';
      message.success(
        `AI 预审完成${roundText}：节点 ${res.reviewed_nodes}/${res.pending_nodes}，关系 ${res.reviewed_relationships}/${res.pending_relationships}${remText}`,
      );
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
        try {
          const result = await kgReviewBatch({ action, doc_id: docId, only_ai_verdict: verdict });
          message.success(`已${verb}：节点 ${result.nodes}，关系 ${result.relationships}`);
          load();
          onChanged();
        } catch (err) {
          message.error(err instanceof Error ? err.message : `批量${verb}失败`);
          throw err; // 保持弹窗不关闭，便于重试
        }
      },
    });
  };

  // 单条人工审核：按节点 ID 通过/拒绝（二次确认后调用批量接口，范围仅该节点）
  const reviewSingleNode = (row: AiVerdictRow, action: 'approve' | 'reject') => {
    const verb = action === 'approve' ? '通过' : '拒绝';
    Modal.confirm({
      title: `确认${verb}节点「${row.name || row.label || row.id}」？`,
      content: `仅处理该待审节点，不影响其他数据。`,
      okText: verb,
      okButtonProps: action === 'reject' ? { danger: true } : undefined,
      onOk: async () => {
        try {
          const result = await kgReviewBatch({ action, node_ids: [row.id] });
          message.success(`已${verb} ${result.nodes} 个节点`);
          load();
          onChanged();
        } catch (err) {
          message.error(err instanceof Error ? err.message : `${verb}失败`);
          throw err;
        }
      },
    });
  };

  // 单条人工审核：按关系 ID 通过/拒绝
  const reviewSingleRel = (row: AiVerdictRow, action: 'approve' | 'reject') => {
    const verb = action === 'approve' ? '通过' : '拒绝';
    Modal.confirm({
      title: `确认${verb}关系「${row.start_node_name || ''} → ${row.end_node_name || ''}」？`,
      content: `关系类型：${row.relation_type || '-'}，仅处理该待审关系。`,
      okText: verb,
      okButtonProps: action === 'reject' ? { danger: true } : undefined,
      onOk: async () => {
        try {
          const result = await kgReviewBatch({ action, rel_ids: [row.id] });
          message.success(`已${verb} ${result.relationships} 条关系`);
          load();
          onChanged();
        } catch (err) {
          message.error(err instanceof Error ? err.message : `${verb}失败`);
          throw err;
        }
      },
    });
  };

  const openResolveModal = (row: AiVerdictRow) => {
    setResolveNode(row);
    setResolveMode('new');
    resolveForm.setFieldsValue({
      canonical_name: row.name || '',
      canonical_code: '',
      aliases: '',
      target_term_id: undefined,
      activate: true,
    });
    setExamTermsLoading(true);
    listExamBasisTerms()
      .then((res) => setExamTerms(res.items || []))
      .catch(() => setExamTerms([]))
      .finally(() => setExamTermsLoading(false));
  };

  const submitResolveExamBasis = async () => {
    if (!resolveNode) return;
    try {
      const values = await resolveForm.validateFields();
      setResolveSubmitting(true);
      const rawAliases = String(values.aliases || '')
        .split(/[,，;；|]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await resolveExamBasisNode(resolveNode.id, {
        mode: resolveMode,
        canonical_name: resolveMode === 'new' ? values.canonical_name : undefined,
        canonical_code: resolveMode === 'new' ? values.canonical_code || undefined : undefined,
        aliases: rawAliases,
        target_term_id: resolveMode === 'alias' ? values.target_term_id : undefined,
        activate: values.activate !== false,
      });
      message.success(
        `已补入字典「${res.term.name} (${res.term.code})」：挂码 ${res.matched_nodes} 节点（激活 ${res.activated_nodes}），关联依据边激活 ${res.activated_relationships}/${res.updated_relationships}`,
      );
      setResolveNode(undefined);
      load();
      onChanged();
    } catch (err) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(err instanceof Error ? err.message : '补字典挂码失败');
    } finally {
      setResolveSubmitting(false);
    }
  };

  // 回归：一键采纳 AI 建议没有撤销手段，这里按血缘整批回滚（仅
  // reviewed_by='ai' 且 active 的行退回 pending，人审结果不受影响）。
  const rollbackAiAdopted = () => {
    Modal.confirm({
      title: '确认回滚 AI 采纳？',
      content: `将把${docId ? '所选文档中' : '全部'}由 AI 采纳通过的节点和关系退回待审核，已同步到业务库的数据会一并失效。人工审核的结果不受影响。`,
      okText: '回滚',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const result = await kgAiAdoptRollback(docId ? { doc_id: docId } : {});
          if (result.invalidation_failed) {
            // 业务库失效未确认：回滚本身成功，但同步失效未完成，仅警告提示
            message.warning(result.invalidation_detail || '业务库数据失效未确认，请稍后核对');
          } else {
            message.success(`已回滚：节点 ${result.nodes}，关系 ${result.relationships}`);
          }
          load();
          onChanged();
        } catch (err) {
          message.error(err instanceof Error ? err.message : '回滚失败');
          throw err;
        }
      },
    });
  };

  const nodeColumns = [
    {
      title: '实体',
      dataIndex: 'name',
      ellipsis: true,
      render: (v: string, r: AiVerdictRow) => {
        const flags = parseQualityFlags(r.quality_flags);
        const noCode = flags.includes('basis_no_dict_code');
        return (
          <Space size={4}>
            <Typography.Text strong>{v}</Typography.Text>
            {noCode && <Tag color="gold" bordered={false}>缺所见码</Tag>}
          </Space>
        );
      },
    },
    { title: '类别', dataIndex: 'label', width: 110 },
    {
      title: '字典码',
      dataIndex: 'dict_term_code',
      width: 130,
      ellipsis: true,
      render: (v: string | null) =>
        v ? <Typography.Text code style={{ fontSize: 12 }}>{v}</Typography.Text> : <Typography.Text type="secondary">无</Typography.Text>,
    },
    { title: 'AI 建议', width: 140, render: (_: unknown, r: AiVerdictRow) => verdictTag(r) },
  ];

  const relColumns = [
    { title: '关系', dataIndex: 'relation_type', width: 180, ellipsis: true },
    { title: '起点', dataIndex: 'start_node_name', width: 140, ellipsis: true },
    { title: '终点', dataIndex: 'end_node_name', ellipsis: true },
    { title: 'AI 建议', width: 140, render: (_: unknown, r: AiVerdictRow) => verdictTag(r) },
    {
      title: '操作',
      width: 110,
      render: (_: unknown, row: AiVerdictRow) => (
        <Space size={0}>
          <Button type="link" size="small" onClick={() => reviewSingleRel(row, 'approve')}>通过</Button>
          <Button type="link" size="small" danger onClick={() => reviewSingleRel(row, 'reject')}>拒绝</Button>
        </Space>
      ),
    },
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
          <Dropdown.Button
            type="primary"
            disabled={!docId}
            loading={reviewing}
            onClick={() => runAiReview(true)}
            menu={{
              items: [
                { key: 'all', label: '全量自动分批预审（跳过已预审）' },
                { key: 'single', label: '单批重审（最多 50 节点 + 50 关系）' },
              ],
              onClick: ({ key }) => runAiReview(key === 'all'),
            }}
          >
            按文档 AI 预审
          </Dropdown.Button>
          <Dropdown menu={{
            items: [
              { key: 'approve', label: '采纳建议通过' },
              { key: 'reject', label: '采纳建议拒绝', danger: true },
            ],
            onClick: ({ key }) => key === 'approve' ? apply('approve', 'approve') : apply('reject', 'reject'),
          }} disabled={!docId || reviewing || loading} trigger={['click']}>
            <Button disabled={!docId || reviewing || loading}>批量处理 <DownOutlined /></Button>
          </Dropdown>
          <Button danger disabled={reviewing || loading} onClick={rollbackAiAdopted}>回滚 AI 采纳</Button>
        </Space>
      </div>
      <Space wrap size={12} style={{ fontSize: 12 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          待审节点 <Badge count={data.nodes.length} color="#0E7490" overflowCount={9999} /> · 待审关系 <Badge count={data.relationships.length} color="#6366F1" overflowCount={9999} />
        </Typography.Text>
        {stats && stats.pending.total > 0 && (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            预审覆盖 {stats.pending.reviewed}/{stats.pending.total}
            {stats.pending.unreviewed > 0
              ? `（待预审 ${stats.pending.unreviewed}${stats.pending.stale ? `，含 ${stats.pending.stale} 条已修改待重审` : ''}）`
              : '（已全覆盖）'}
          </Typography.Text>
        )}
        {stats && stats.calibration.human_total > 0 && stats.calibration.agreement_rate != null && (
          <Tooltip title={`人工一致 ${stats.calibration.human_agreed} 条 / 推翻 ${stats.calibration.human_overridden} 条；AI 采纳 ${stats.calibration.ai_adopted} 条`}>
            <Tag color={stats.calibration.agreement_rate >= 0.8 ? 'green' : 'orange'} bordered={false} style={{ marginInlineEnd: 0 }}>
              人机一致率 {(stats.calibration.agreement_rate * 100).toFixed(0)}%（{stats.calibration.human_total} 条人审）
            </Tag>
          </Tooltip>
        )}
        {pendingMeta.hasMore && pendingMeta.total != null && (
          <Typography.Text type="warning" style={{ fontSize: 12 }}>
            仅显示前 {data.nodes.length + data.relationships.length} 条，共 {pendingMeta.total} 条，请先批量处理或按文档筛选
          </Typography.Text>
        )}
      </Space>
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
          width: 210,
          render: (_, row) => {
            const canResolveBasis = row.label === 'ExamBasis' && !row.dict_term_code;
            return (
              <Space size={0} wrap>
                <Button type="link" size="small" onClick={() => reviewSingleNode(row, 'approve')}>通过</Button>
                <Button type="link" size="small" danger onClick={() => reviewSingleNode(row, 'reject')}>拒绝</Button>
                <Button type="link" size="small" onClick={() => setReviewedNode(row)}>AI 审核</Button>
                {canResolveBasis && (
                  <Button type="link" size="small" icon={<BookOutlined />} onClick={() => openResolveModal(row)}>
                    补字典
                  </Button>
                )}
              </Space>
            );
          },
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
      <Modal
        title={`一键补检查所见字典 · ${resolveNode?.name || ''}`}
        open={Boolean(resolveNode)}
        onCancel={() => setResolveNode(undefined)}
        onOk={submitResolveExamBasis}
        confirmLoading={resolveSubmitting}
        okText="写入字典并重挂码"
        cancelText="取消"
        destroyOnClose
      >
        <Form form={resolveForm} layout="vertical" size="small">
          <Form.Item label="收录方式">
            <Radio.Group value={resolveMode} onChange={(e) => setResolveMode(e.target.value)}>
              <Radio value="new">新增标准词</Radio>
              <Radio value="alias">归入已有词条别名</Radio>
            </Radio.Group>
          </Form.Item>
          {resolveMode === 'new' ? (
            <>
              <Form.Item
                label="规范所见名 (canonical_name)"
                name="canonical_name"
                rules={[{ required: true, message: '请输入规范所见名' }]}
              >
                <Input placeholder="例如：ST段弓背向上型抬高" />
              </Form.Item>
              <Form.Item
                label="标准编码 (canonical_code，留空自动按规范名归一)"
                name="canonical_code"
              >
                <Input placeholder="留空自动生成，如 st段弓背向上型抬高" />
              </Form.Item>
              <Form.Item label="附加别名（可选，逗号/竖线分隔）" name="aliases">
                <Input placeholder="例如：ST段抬高, 弓背抬高" />
              </Form.Item>
            </>
          ) : (
            <Form.Item
              label="归入目标标准词"
              name="target_term_id"
              rules={[{ required: true, message: '请选择已有标准词' }]}
            >
              <Select
                showSearch
                loading={examTermsLoading}
                optionFilterProp="label"
                placeholder="搜索并选择已有 ExamBasis 标准词"
                options={examTerms.map((t) => ({
                  value: t.id,
                  label: `${t.name} (${t.code})${t.aliases.length ? ` · 别名: ${t.aliases.slice(0, 3).join(' / ')}` : ''}`,
                }))}
              />
            </Form.Item>
          )}
          <Form.Item
            label="挂码后自动激活该节点及无其他告警的关联依据边"
            name="activate"
            valuePropName="checked"
          >
            <Switch />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
