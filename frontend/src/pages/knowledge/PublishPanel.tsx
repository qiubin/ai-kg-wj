import {
  CheckCircleOutlined,
  CloudUploadOutlined,
  ReloadOutlined,
  RollbackOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Steps,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  createPublishBatch,
  getPublishBatch,
  listPublishBatches,
  publishPrecheck,
  retryPublishBatch,
  rollbackPublishBatch,
  verifyPublishBatch,
  type PublishBatchSummary,
  type PublishPrecheckResult,
} from '../../api/knowledge';

const BATCH_STATUS_META: Record<string, { color: string; label: string }> = {
  prechecked: { color: 'blue', label: '预检演练' },
  publishing: { color: 'processing', label: '同步中' },
  synced_pending_verify: { color: 'gold', label: '业务库已写入 · 待 CDSS 验证' },
  verified: { color: 'green', label: 'CDSS 消费验证通过' },
  partial_failed: { color: 'red', label: '部分失败（可重试）' },
  rolled_back: { color: 'default', label: '已撤回' },
};

function stepStatus(value?: string): 'finish' | 'process' | 'error' | 'wait' {
  if (value === 'done') return 'finish';
  if (value === 'failed' || value === 'partial_failed') return 'error';
  if (value === 'running' || value === 'partial' || value === 'dry_run') return 'process';
  return 'wait';
}

export function PublishPanel({
  docs,
  nodes,
  onChanged,
}: {
  docs: { id: string; filename: string }[];
  nodes: { label?: string; name?: string; dict_term_code?: string | null; code?: string | null; status?: string }[];
  onChanged: () => void;
}) {
  const diseaseOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of nodes) {
      if (n.label !== 'Disease') continue;
      const code = String(n.dict_term_code || n.code || '').trim();
      if (code && !map.has(code)) {
        map.set(code, `${n.name || code} (${code})`);
      }
    }
    return Array.from(map.entries()).map(([value, label]) => ({ value, label }));
  }, [nodes]);

  const [diseaseCodes, setDiseaseCodes] = useState<string[]>(['I21.900', 'I21.300x004']);
  const [docId, setDocId] = useState<string | undefined>();
  const [prechecking, setPrechecking] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [precheck, setPrecheck] = useState<PublishPrecheckResult | null>(null);
  const [batches, setBatches] = useState<PublishBatchSummary[]>([]);
  const [loadingBatches, setLoadingBatches] = useState(false);
  const [detailBatch, setDetailBatch] = useState<PublishBatchSummary | null>(null);
  const [verifyBatch, setVerifyBatch] = useState<PublishBatchSummary | null>(null);
  const [verifyUrl, setVerifyUrl] = useState('');
  const [verifying, setVerifying] = useState(false);

  const loadBatches = useCallback(() => {
    setLoadingBatches(true);
    listPublishBatches(30)
      .then((res) => setBatches(res.items || []))
      .catch(() => message.error('读取发布批次失败'))
      .finally(() => setLoadingBatches(false));
  }, []);

  useEffect(() => {
    loadBatches();
  }, [loadBatches]);

  const runPrecheck = async () => {
    if (!diseaseCodes.length) {
      message.warning('请先选择至少一个病种编码');
      return;
    }
    setPrechecking(true);
    try {
      const res = await publishPrecheck({ disease_codes: diseaseCodes, doc_id: docId, include_dry_run: true });
      setPrecheck(res);
      if (res.passed) {
        message.success('发布预检通过，可执行试跑或正式发布');
      } else {
        message.warning(`发布预检发现 ${res.blockers.length} 项阻断，请先处理后再发布`);
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || err?.message || '发布预检失败');
    } finally {
      setPrechecking(false);
    }
  };

  const runPublish = (dryRun: boolean) => {
    Modal.confirm({
      title: dryRun ? '确认创建预检演练批次（不写业务库）？' : '确认正式发布写入 Oracle 业务库？',
      content: `病种：${diseaseCodes.join('、')}${docId ? '（限定单文档）' : '（全库范围）'}`,
      okText: dryRun ? '试跑演练' : '正式发布',
      cancelText: '取消',
      onOk: async () => {
        setPublishing(true);
        try {
          const batch = await createPublishBatch({
            disease_codes: diseaseCodes,
            doc_id: docId,
            dry_run: dryRun,
          });
          message.success(
            dryRun
              ? `预检演练批次已记录：${batch.id}`
              : `发布完成（${BATCH_STATUS_META[batch.status]?.label || batch.status}）：${batch.id}`,
          );
          loadBatches();
          onChanged();
        } catch (err: any) {
          message.error(err?.response?.data?.detail || err?.message || '发布失败');
          throw err;
        } finally {
          setPublishing(false);
        }
      },
    });
  };

  const handleRetry = async (batchId: string) => {
    try {
      const updated = await retryPublishBatch(batchId);
      message.success(`重试完成，当前状态：${BATCH_STATUS_META[updated.status]?.label || updated.status}`);
      loadBatches();
    } catch (err: any) {
      message.error(err?.response?.data?.detail || err?.message || '重试失败');
    }
  };

  const handleRollback = (batch: PublishBatchSummary) => {
    Modal.confirm({
      title: `确认撤回发布批次「${batch.name}」？`,
      content: '将失效本批次写入的独有关系、标准和规则；被其他已发布专病共享的概念节点会自动跳过保护。',
      okText: '确认撤回',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const res = await rollbackPublishBatch(batch.id, false);
          if (res.invalidation_failed) {
            message.warning(res.invalidation_detail || '业务库失效失败，批次保持原状态');
          } else {
            const skipped = res.skipped_shared_nodes?.length || 0;
            message.success(`批次已撤回：失效 ${res.invalidated} 项${skipped ? `，自动保护 ${skipped} 个共享概念节点` : ''}`);
          }
          loadBatches();
          onChanged();
        } catch (err: any) {
          message.error(err?.response?.data?.detail || err?.message || '撤回失败');
          throw err;
        }
      },
    });
  };

  const submitVerify = async () => {
    if (!verifyBatch) return;
    setVerifying(true);
    try {
      const res = await verifyPublishBatch(verifyBatch.id, verifyUrl.trim() ? { verify_url: verifyUrl.trim() } : {});
      if (res.verified) {
        message.success(res.message);
      } else {
        message.warning(res.message);
      }
      setVerifyBatch(null);
      loadBatches();
    } catch (err: any) {
      message.error(err?.response?.data?.detail || err?.message || 'CDSS 验证调用失败');
    } finally {
      setVerifying(false);
    }
  };

  const openDetail = async (batchId: string) => {
    try {
      const detail = await getPublishBatch(batchId);
      setDetailBatch(detail);
    } catch {
      message.error('加载批次详情失败');
    }
  };

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Card
        size="small"
        title="专病发布预检与交付（审核通过 → 发布预检 → Oracle 写入 → CDSS 消费验证）"
        extra={
          <Button
            size="small"
            onClick={() => setDiseaseCodes(['I21.900', 'I21.300x004'])}
          >
            快捷选定：急性心肌梗死双病种
          </Button>
        }
      >
        <Space wrap style={{ marginBottom: 12 }}>
          <Select
            mode="tags"
            placeholder="选择或输入病种 ICD10 编码"
            style={{ minWidth: 360 }}
            value={diseaseCodes}
            onChange={(vals) => setDiseaseCodes(vals)}
            options={diseaseOptions}
          />
          <Select
            placeholder="限定来源文档（可选，默认全库）"
            style={{ width: 260 }}
            value={docId}
            onChange={setDocId}
            allowClear
            showSearch
            optionFilterProp="label"
            options={docs.map((d) => ({ value: d.id, label: d.filename }))}
          />
          <Button
            type="primary"
            icon={<SafetyCertificateOutlined />}
            loading={prechecking}
            onClick={runPrecheck}
          >
            运行发布预检
          </Button>
          <Button
            disabled={!precheck?.passed || publishing}
            onClick={() => runPublish(true)}
          >
            试跑演练 (Dry-Run)
          </Button>
          <Button
            type="primary"
            danger
            icon={<CloudUploadOutlined />}
            disabled={!precheck?.passed || publishing}
            loading={publishing}
            onClick={() => runPublish(false)}
          >
            正式写入 Oracle
          </Button>
        </Space>

        {precheck && (
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Steps
              size="small"
              items={[
                { title: '审核通过', status: stepStatus(precheck.stages.review) },
                { title: '发布预检', status: stepStatus(precheck.stages.precheck) },
                { title: 'Oracle 写入', status: stepStatus(precheck.stages.oracle_sync) },
                { title: 'CDSS 消费验证', status: stepStatus(precheck.stages.cdss_verify) },
              ]}
            />
            <Space wrap size={8}>
              <Tag color="blue" bordered={false}>
                拟发布：节点 {precheck.counts.active_nodes} / 关系 {precheck.counts.active_relationships} / 标准 {precheck.counts.active_standards} / 规则 {precheck.counts.active_rules}
              </Tag>
              {precheck.matchable_coding.coded_rate != null && (
                <Tag color={precheck.matchable_coding.coded_rate >= 0.9 ? 'green' : 'gold'} bordered={false}>
                  必匹配类挂码率 {(precheck.matchable_coding.coded_rate * 100).toFixed(0)}%（{precheck.matchable_coding.coded}/{precheck.matchable_coding.total}）
                </Tag>
              )}
            </Space>
            {precheck.blockers.length > 0 ? (
              <Alert
                type="error"
                showIcon
                message={`发布预检拦截（${precheck.blockers.length} 项阻断，修复后才能发布）`}
                description={
                  <ul style={{ margin: 0, paddingLeft: 18, maxHeight: 180, overflowY: 'auto' }}>
                    {precheck.blockers.map((b, idx) => (
                      <li key={idx}>
                        <Typography.Text code>{b.code}</Typography.Text> {b.message}
                      </li>
                    ))}
                  </ul>
                }
              />
            ) : (
              <Alert
                type="success"
                showIcon
                message="发布预检全部通过：引用链完整、必匹配业务编码与同步载荷一致"
              />
            )}
            {precheck.warnings.map((w, idx) => (
              <Alert key={idx} type="warning" showIcon message={w.message} />
            ))}
          </Space>
        )}
      </Card>

      <Card
        size="small"
        title="专病发布批次记录"
        extra={<Button size="small" icon={<ReloadOutlined />} loading={loadingBatches} onClick={loadBatches}>刷新</Button>}
      >
        <Table
          size="small"
          rowKey="id"
          loading={loadingBatches}
          dataSource={batches}
          pagination={{ pageSize: 8, showSizeChanger: false }}
          columns={[
            { title: '批次', dataIndex: 'name', ellipsis: true },
            {
              title: '病种编码',
              dataIndex: 'disease_codes',
              width: 220,
              render: (codes: string[]) => (codes || []).map((c) => <Tag key={c} bordered={false}>{c}</Tag>),
            },
            {
              title: '交付状态',
              dataIndex: 'status',
              width: 210,
              render: (st: string) => {
                const meta = BATCH_STATUS_META[st] || { color: 'default', label: st };
                return <Tag color={meta.color} bordered={false}>{meta.label}</Tag>;
              },
            },
            {
              title: '条目统计',
              width: 180,
              render: (_, row) => {
                const c = row.item_counts || {};
                return (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    已同步 {c.synced || 0} / 失败 {c.failed || 0} / 保护跳过 {c.skipped_shared || 0}
                  </Typography.Text>
                );
              },
            },
            { title: '创建时间', dataIndex: 'created_at', width: 170, render: (v: string) => new Date(v).toLocaleString() },
            {
              title: '操作',
              width: 260,
              render: (_, row) => (
                <Space size={0} wrap>
                  <Button type="link" size="small" onClick={() => openDetail(row.id)}>详情</Button>
                  {row.status === 'partial_failed' && (
                    <Button type="link" size="small" onClick={() => handleRetry(row.id)}>重试失败项</Button>
                  )}
                  {(row.status === 'synced_pending_verify' || row.status === 'verified') && (
                    <Button
                      type="link"
                      size="small"
                      icon={<CheckCircleOutlined />}
                      onClick={() => { setVerifyBatch(row); setVerifyUrl(''); }}
                    >
                      CDSS 验证
                    </Button>
                  )}
                  {row.status !== 'rolled_back' && row.status !== 'prechecked' && (
                    <Button
                      type="link"
                      size="small"
                      danger
                      icon={<RollbackOutlined />}
                      onClick={() => handleRollback(row)}
                    >
                      撤回
                    </Button>
                  )}
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Drawer
        title={`批次详情 · ${detailBatch?.name || ''}`}
        open={Boolean(detailBatch)}
        onClose={() => setDetailBatch(null)}
        width={780}
      >
        {detailBatch && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Steps
              size="small"
              items={[
                { title: '审核通过', status: stepStatus(detailBatch.stages?.review) },
                { title: '发布预检', status: stepStatus(detailBatch.stages?.precheck) },
                { title: 'Oracle 写入', status: stepStatus(detailBatch.stages?.oracle_sync) },
                { title: 'CDSS 消费验证', status: stepStatus(detailBatch.stages?.cdss_verify) },
              ]}
            />
            <Table
              size="small"
              rowKey={(r) => `${r.entity_type}:${r.local_id}`}
              dataSource={detailBatch.items || []}
              pagination={{ pageSize: 12, showSizeChanger: false }}
              columns={[
                { title: '类型', dataIndex: 'entity_type', width: 120 },
                { title: '名称', dataIndex: 'name', ellipsis: true },
                { title: '标准码', dataIndex: 'std_code', width: 130, render: (v: string) => v ? <Typography.Text code>{v}</Typography.Text> : '—' },
                { title: '状态', dataIndex: 'status', width: 120, render: (v: string) => <Tag bordered={false}>{v}</Tag> },
                { title: '业务 ID / 错误', width: 180, ellipsis: true, render: (_, r) => r.error_message || r.business_id || '—' },
              ]}
            />
          </Space>
        )}
      </Drawer>

      <Modal
        title={`CDSS 消费验证 · ${verifyBatch?.name || ''}`}
        open={Boolean(verifyBatch)}
        onCancel={() => setVerifyBatch(null)}
        onOk={submitVerify}
        confirmLoading={verifying}
        okText="执行验证"
        cancelText="取消"
      >
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            将使用内置 STEMI 样例病例调用业务 CDSS 推荐/回读接口，校验返回中是否命中本批目标病种编码或名称。
          </Typography.Text>
          <Input
            placeholder="CDSS 验证接口 URL（留空则使用系统配置的 cdss_verify_url）"
            value={verifyUrl}
            onChange={(e) => setVerifyUrl(e.target.value)}
          />
        </Space>
      </Modal>
    </Space>
  );
}
