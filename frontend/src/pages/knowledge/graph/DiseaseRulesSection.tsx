import { Alert, Button, Modal, Popconfirm, Select, Space, Tag, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { SeqTable } from '../../../components/SeqTable';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import {
  approveBasisStandard,
  approveGeneratedRule,
  listBasisStandards,
  listGeneratedRules,
  listRuleCategoryConfigs,
  rejectBasisStandard,
  rejectGeneratedRule,
  type BasisStandard,
  type GeneratedRule,
  type RuleCategoryConfig,
} from '../../../api/knowledge';
import { RuleDetailDrawer } from '../ruleWorkbench/RuleDetailDrawer';
import { ReviewNote } from '../ruleWorkbench/ReviewNote';
import { useRuleReviewEditors } from '../ruleWorkbench/useRuleReviewEditors';
import type { DocumentItem } from '../../../types';
import { useReviewViewState } from './reviewViewState';
import { errorText } from './constants';

const STATUS_LABELS: Record<string, { text: string; color: string }> = {
  pending: { text: '待审核', color: 'gold' },
  stale: { text: '待重新确认', color: 'orange' },
  active: { text: '已通过', color: 'green' },
};

function StatusTag({
  status,
  reviewedBy,
  blockingReasons,
}: {
  status?: string;
  reviewedBy?: string | null;
  blockingReasons?: string[];
}) {
  if (!status) return <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未知</Tag>;
  return <ReviewNote status={status} reviewedBy={reviewedBy} blockingReasons={blockingReasons} pill />;
}

export function DiseaseRulesSection({
  section,
  diseaseCode,
  docMap,
  refreshKey,
  onChanged,
}: {
  section: 'standards' | 'rules';
  diseaseCode: string;
  docMap: Record<string, DocumentItem>;
  refreshKey: number;
  onChanged: () => void;
}) {
  const viewKey = `${diseaseCode}:${section}`;
  const [page, setPage] = useReviewViewState(`${viewKey}:page`, 1);
  const [pageSize, setPageSize] = useReviewViewState(`${viewKey}:size`, DEFAULT_TABLE_PAGE_SIZE);
  const [status, setStatus] = useReviewViewState<string | undefined>(`${viewKey}:status`, undefined);
  const [ruleCategory, setRuleCategory] = useReviewViewState<string | undefined>(`${viewKey}:cat`, undefined);
  const [categoryConfigs, setCategoryConfigs] = useState<RuleCategoryConfig[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [total, setTotal] = useState(0);
  const [standards, setStandards] = useState<BasisStandard[]>([]);
  const [rules, setRules] = useState<GeneratedRule[]>([]);

  const [detailRule, setDetailRule] = useState<GeneratedRule | null>(null);
  const [processing, setProcessing] = useState(false);
  const changed = () => {
    setDetailRule(null);
    onChanged();
  };
  const { openEditStandard, openEditRule, dialogs } = useRuleReviewEditors(changed);

  const changeStatus = async (operation: () => Promise<unknown>, successText: string) => {
    if (processing) return;
    setProcessing(true);
    try {
      await operation();
      message.success(successText);
      changed();
    } catch (err) {
      message.error(errorText(err));
    } finally {
      setProcessing(false);
    }
  };

  const approveRule = (rule: GeneratedRule) => changeStatus(() => approveGeneratedRule(rule.id), '组合规则已通过审核');

  const rejectRule = (rule: GeneratedRule) => {
    Modal.confirm({
      title: '确认不采用这条组合规则？',
      okText: '确认不采用',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: () => changeStatus(() => rejectGeneratedRule(rule.id, '人工不采用'), '组合规则已移除'),
    });
  };

  const openRuleStandard = async (standardId?: string | null) => {
    if (!standardId) return;
    try {
      const pageSize = 200;
      for (let page = 1; ; page += 1) {
        const result = await listBasisStandards({ disease_code: diseaseCode, page, page_size: pageSize });
        const standard = result.items.find((item) => item.id === standardId);
        if (standard) {
          openEditStandard(standard);
          return;
        }
        if (!result.items.length || page * pageSize >= result.total) break;
      }
      message.warning('未找到对应的单项标准');
    } catch (err) {
      message.error(errorText(err));
    }
  };

  useEffect(() => {
    listRuleCategoryConfigs().then(setCategoryConfigs).catch(() => {});
  }, []);

  useEffect(() => {
    if (!diseaseCode) {
      setStandards([]);
      setRules([]);
      setTotal(0);
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    if (section === 'standards') {
      listBasisStandards({ disease_code: diseaseCode, page, page_size: pageSize, status, exclude_rejected: true })
        .then((res) => {
          if (cancelled) return;
          setStandards(res.items || []);
          setTotal(res.total);
          const lastPage = Math.max(1, Math.ceil(res.total / pageSize));
          if (page > lastPage) setPage(lastPage);
        })
        .catch((err) => {
          if (!cancelled) setError(errorText(err));
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    } else {
      listGeneratedRules({
        disease_code: diseaseCode,
        page,
        page_size: pageSize,
        status,
        rule_category: ruleCategory as 'suspected' | 'differential' | undefined,
        exclude_rejected: true,
      })
        .then((res) => {
          if (cancelled) return;
          setRules(res.items || []);
          setTotal(res.total);
          const lastPage = Math.max(1, Math.ceil(res.total / pageSize));
          if (page > lastPage) setPage(lastPage);
        })
        .catch((err) => {
          if (!cancelled) setError(errorText(err));
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }
    return () => {
      cancelled = true;
    };
  }, [section, diseaseCode, page, pageSize, status, ruleCategory, refreshKey, setPage]);

  if (!diseaseCode) {
    return (
      <Alert
        type="info"
        showIcon
        message="未配置疾病标准编码"
        description="请在「节点详情」中补充 ICD-10 疾病编码并保存，系统将自动关联该病种的单项标准与组合规则。"
      />
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Space size={8} wrap>
        <Select
          size="small"
          allowClear
          showSearch={SEARCHABLE_SELECT}
          placeholder="全部审核状态"
          style={{ width: 165 }}
          value={status}
          onChange={(value) => {
            setStatus(value);
            setPage(1);
          }}
          options={[
            { value: 'pending', label: STATUS_LABELS.pending.text },
            { value: 'stale', label: STATUS_LABELS.stale.text },
            { value: 'active', label: STATUS_LABELS.active.text },
          ]}
        />
        <Select
          size="small"
          allowClear
          placeholder="全部规则分类"
          style={{ width: 155 }}
          value={ruleCategory}
          onChange={(value) => {
            setRuleCategory(value);
            setPage(1);
          }}
          options={
            categoryConfigs.length > 0
              ? categoryConfigs.map((c) => ({ value: c.category, label: c.display_name }))
              : [
                  { value: 'suspected', label: '疑似疾病规则' },
                  { value: 'differential', label: '鉴别诊断规则' },
                ]
          }
        />
      </Space>
      {error && <Alert type="error" showIcon message="加载失败" description={error} />}

      {section === 'standards' ? (
        <SeqTable<BasisStandard>
          size="small"
          rowKey="id"
          loading={loading}
          dataSource={standards}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50],
            showTotal: (t) => `共 ${t} 条`,
            onChange: (p, ps) => {
              setPage(pageSize === ps ? p : 1);
              setPageSize(ps);
            },
          }}
          locale={{ emptyText: status ? '没有符合该状态的单项标准' : '该病种暂无单项标准' }}
          columns={[
            {
              title: '指标项',
              dataIndex: 'item_name',
              width: 220,
              render: (v: string, row) => (
                <div>
                  <Typography.Text strong style={{ fontSize: 13 }}>{v}</Typography.Text>
                  {row.item_code && <div className="tpl-code" style={{ fontSize: 11.5 }}>{row.item_code}</div>}
                </div>
              ),
            },
            {
              title: '判定标准',
              dataIndex: 'judgment_text',
              render: (v: string) => <span style={{ fontSize: 12.5, color: '#0F172A' }}>{v || '—'}</span>,
            },
            {
              title: '状态',
              width: 96,
              render: (_, row) => (
                <StatusTag status={row.status} reviewedBy={row.reviewed_by} blockingReasons={row.blocking_reasons} />
              ),
            },
            {
              title: '来源与依据',
              width: 280,
              render: (_, row) => (
                <Space direction="vertical" size={2} style={{ maxWidth: 260 }}>
                  <Typography.Text style={{ fontSize: 12, color: '#475569' }} ellipsis={{ tooltip: true }}>
                    {(row.doc_id ? docMap[row.doc_id]?.filename : undefined) || row.source_name || row.doc_id || '—'}
                  </Typography.Text>
                  {row.evidence_text && (
                    <Typography.Text type="secondary" style={{ fontSize: 11.5 }} ellipsis={{ tooltip: row.evidence_text }}>
                      {row.evidence_text}
                    </Typography.Text>
                  )}
                </Space>
              ),
            },
            {
              title: '操作',
              width: 185,
              render: (_, row) => (
                <Space size={4} wrap>
                  <Button type="link" size="small" disabled={loading || processing} onClick={() => openEditStandard(row)}>修改</Button>
                  {(row.status === 'pending' || row.status === 'stale') && (
                    <Button type="link" size="small" disabled={loading || processing}
                      onClick={() => void changeStatus(() => approveBasisStandard(row.id), '单项标准已通过审核')}>通过</Button>
                  )}
                  <Popconfirm title={`确认不采用「${row.item_name}」？`} okText="确认" cancelText="取消"
                    onConfirm={() => changeStatus(() => rejectBasisStandard(row.id, '人工不采用'), '单项标准已移除')}>
                    <Button type="link" size="small" danger disabled={loading || processing}>不采用</Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      ) : (
        <SeqTable<GeneratedRule>
          size="small"
          rowKey="id"
          loading={loading}
          dataSource={rules}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50],
            showTotal: (t) => `共 ${t} 条`,
            onChange: (p, ps) => {
              setPage(pageSize === ps ? p : 1);
              setPageSize(ps);
            },
          }}
          locale={{ emptyText: status ? '没有符合该状态的组合规则' : '该病种暂无组合规则' }}
          columns={[
            {
              title: '规则分类',
              width: 112,
              render: (_, row) => {
                const cat = row.rule_category || (row.condition?.logic_mode === 'differential' ? 'differential' : 'suspected');
                const matched = categoryConfigs.find((c) => c.category === cat);
                const label = matched?.display_name || (cat === 'differential' ? '鉴别诊断' : cat === 'suspected' ? '疑似疾病' : cat);
                const color = cat === 'differential' ? 'purple' : cat === 'suspected' ? 'blue' : 'cyan';
                return (
                  <Tag color={color} style={{ margin: 0 }}>
                    {label}
                  </Tag>
                );
              },
            },
            {
              title: '判定条件 / 鉴别要点',
              dataIndex: 'condition_text',
              render: (v: string) => (
                <span style={{ fontSize: 12.5, color: '#0F172A', lineHeight: 1.6, wordBreak: 'break-word' }}>
                  {v}
                </span>
              ),
            },
            {
              title: '状态',
              width: 96,
              render: (_, row) => (
                <StatusTag status={row.status} reviewedBy={row.reviewed_by} blockingReasons={row.blocking_reasons} />
              ),
            },
            {
              title: '来源',
              width: 220,
              render: (_, row) => {
                const docName = row.doc_id ? docMap[row.doc_id]?.filename : undefined;
                return (
                  <Typography.Text style={{ fontSize: 12, color: '#475569' }} ellipsis={{ tooltip: true }}>
                    {docName || row.doc_id || '多篇指南融合'}
                  </Typography.Text>
                );
              },
            },
            {
              title: '操作',
              width: 165,
              render: (_, row) => (
                <Space size={4} wrap>
                  <Button type="link" size="small" disabled={loading || processing} onClick={() => setDetailRule(row)}>审核与试算</Button>
                  <Button type="link" size="small" disabled={loading || processing} onClick={() => openEditRule(row)}>修改</Button>
                </Space>
              ),
            },
          ]}
        />
      )}
      <RuleDetailDrawer
        detailRule={detailRule}
        onClose={() => setDetailRule(null)}
        handleApproveRule={approveRule}
        handleRejectRule={rejectRule}
        openEditRule={openEditRule}
        openEditStandardById={openRuleStandard}
      />
      {dialogs}
    </div>
  );
}
