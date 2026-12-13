import { FileTextOutlined, PlusOutlined, RobotOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Col, Descriptions, Form, Input, Modal, Popconfirm, Row, Segmented, Select, Space, Tag, Tooltip, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useMemo, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import { SeqTable } from '../../../components/SeqTable';
import { SEARCHABLE_SELECT } from '../../../utils/selectSearch';
import {
  createKgRelationship,
  updateKgRelationship,
  listKgNodeRelationships,
  listKgNodesPage,
  type KgNodeRelationshipItem,
  type KgNodeRelationshipsPage,
} from '../../../api/knowledge';
import {
  buildEditableRelationFields,
  CatPill,
  CUSTOM_RELATION,
  DEFAULT_LABEL_MAP,
  errorText,
  extractIssueTags,
  GRAPH_QUALITY_FLAG_LABELS,
  RelationPropertyFields,
  relationPropertyValues,
  type GraphRelationDefinition,
  type MergeNodeRow,
} from './constants';

import { confirmStatement, readClaims, reviewScopes, SUPPORT_LABELS, type SourceDetails } from './relationReview';
import { useReviewViewState } from './reviewViewState';

export interface RelationsAiTriggerOptions {
  targetRelIds: string[];
  relScopeLabel: string;
  relationTypeOptions: { value: string; label: string }[];
}

const REL_PROP_SHORT: Record<string, string> = {
  condition: '条件',
  population: '人群',
  usage_note: '说明',
  recommendation_class: '推荐类别',
  evidence_level: '证据等级',
  direction: '方向',
  polarity: '极性',
  role: '角色',
  strength: '权重',
  reference_range: '参考范围',
  source_name: '章节',
};

const REVIEW_LABELS: Record<string, string> = {
  SUPPORTED: '支持', PARTIAL: '部分支持', CONFLICT: '冲突', UNKNOWN: '未确认',
};

function EvidenceReview({ source }: { source?: SourceDetails }) {
  const review = source?.verification;
  return (
    <>
      {source?.doc_title && <Typography.Text type="secondary">来源文档 · {source.doc_title}</Typography.Text>}
      {source?.scope_heading && <Typography.Text type="secondary">来源章节 · {source.scope_heading}</Typography.Text>}
      {source?.source_row && <div style={{ whiteSpace: 'pre-wrap' }}>原表行 · {source.source_row}</div>}
      {source?.source_prefix && <div>引句前文 · {source.source_prefix}</div>}
      {source?.source_suffix && <div>引句后文 · {source.source_suffix}</div>}
      {review && (
        <div>
          <Tag color={review.verdict === 'SUPPORTED' ? 'green' : 'orange'}>
            模型复核 · {REVIEW_LABELS[review.verdict] || '未确认'}
          </Tag>
          {review.reason} <Typography.Text type="secondary">（{review.model}）</Typography.Text>
        </div>
      )}
    </>
  );
}

type QuotePart = { quote: string; page?: number; section?: string; chunkIndex?: number };

function parseRelEvidence(raw?: string | null): (QuotePart & { fragments?: QuotePart[] }) | null {
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const doc = parsed as { quote?: unknown; page_no?: unknown; section_title?: unknown; section?: unknown; chunk_index?: unknown; fragments?: unknown };
      if (typeof doc.quote === 'string' && doc.quote.trim()) {
        return {
          quote: doc.quote.trim(),
          fragments: Array.isArray(doc.fragments) ? doc.fragments.flatMap(part => {
            if (!part || typeof part.quote !== 'string' || !part.quote.trim()) return [];
            return [{ quote: part.quote, page: part.page_no, section: part.section_title, chunkIndex: part.chunk_index }];
          }) : undefined,
          page: typeof doc.page_no === 'number' ? doc.page_no : undefined,
          section: typeof doc.section_title === 'string' ? doc.section_title : (typeof doc.section === 'string' ? doc.section : undefined),
          chunkIndex: typeof doc.chunk_index === 'number' ? doc.chunk_index : undefined,
        };
      }
    } else if (Array.isArray(parsed) && typeof parsed[0] === 'string' && parsed[0].trim()) {
      return { quote: parsed[0].trim() };
    }
  } catch {
    return null;
  }
  return null;
}

/** 独立「新建关联关系」弹窗：目标节点远程搜索（每次最多 30 条），彻底移除常驻 2000 项下拉渲染开销。 */
export function NewRelationModal({
  open,
  onClose,
  selectedNode,
  labelToNameMap,
  relationOptionsFor,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  selectedNode: MergeNodeRow & Record<string, any>;
  labelToNameMap: Record<string, string>;
  relationOptionsFor: (source: string, target: string) => GraphRelationDefinition[];
  onCreated: () => Promise<void> | void;
}) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const [searching, setSearching] = useState(false);
  const [searchKw, setSearchKw] = useState('');
  const [targetCandidates, setTargetCandidates] = useState<{ id: string; name: string; label: string }[]>([]);

  const direction = Form.useWatch('direction', form) || 'outbound';
  const targetId = Form.useWatch('target_node_id', form);
  const relType = Form.useWatch('relation_type', form);

  useEffect(() => {
    if (!open) return;
    form.resetFields();
    form.setFieldsValue({ direction: 'outbound' });
    setSearchKw('');
  }, [open, form, selectedNode.id]);

  useEffect(() => {
    if (!open) return;
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => {
      setSearching(true);
      listKgNodesPage(
        {
          page: 1,
          page_size: 30,
          keyword: searchKw.trim() || undefined,
          exclude_id: selectedNode.id,
          include_summary: false,
        },
        ctrl.signal,
      )
        .then((res) => {
          if (!ctrl.signal.aborted) {
            setTargetCandidates(
              (res.items || []).map((n: any) => ({ id: n.id, name: n.name, label: n.label })),
            );
          }
        })
        .catch(() => {})
        .finally(() => {
          if (!ctrl.signal.aborted) setSearching(false);
        });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [open, searchKw, selectedNode.id]);

  const targetNode = targetCandidates.find((n) => n.id === targetId);
  const relOptions = targetNode
    ? relationOptionsFor(
        direction === 'outbound' ? selectedNode.label : targetNode.label,
        direction === 'outbound' ? targetNode.label : selectedNode.label,
      )
    : [];
  const selectedDef = relOptions.find((r) => r.code === relType);

  const handleSubmit = async () => {
    if (saving) return;
    try {
      const vals = await form.validateFields();
      if (!targetNode) {
        message.warning('请选择目标节点');
        return;
      }
      const isOutbound = vals.direction === 'outbound';
      const definition = relOptions.find((r) => r.code === vals.relation_type);
      const customName = String(vals.relation_name || '').trim();
      if (!definition && (vals.relation_type !== CUSTOM_RELATION || !customName)) {
        message.warning('请选择关系类型或填写自定义关系名称');
        return;
      }
      setSaving(true);
      await createKgRelationship({
        doc_id: selectedNode.doc_id || undefined,
        start_node_id: isOutbound ? selectedNode.id : targetNode.id,
        start_node_name: isOutbound ? selectedNode.name : targetNode.name,
        end_node_id: isOutbound ? targetNode.id : selectedNode.id,
        end_node_name: isOutbound ? targetNode.name : selectedNode.name,
        relation_type: definition?.code || customName,
        relation_name: definition ? definition.name || definition.code : customName,
        properties: relationPropertyValues(definition?.properties || [], vals.properties),
        status: 'active',
      });
      message.success('已添加关联关系');
      onClose();
      await onCreated();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) {
        message.error(`添加关系失败：${errorText(err)}`);
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={`新建关联关系 · ${selectedNode.name}`}
      open={open}
      zIndex={1200}
      width={560}
      destroyOnClose
      onCancel={onClose}
      onOk={() => void handleSubmit()}
      confirmLoading={saving}
      okText="添加关系"
      cancelText="取消"
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{ direction: 'outbound' }}
        onValuesChange={(changed) => {
          if ('direction' in changed || 'target_node_id' in changed) {
            form.setFieldValue('relation_type', undefined);
          }
          if ('direction' in changed || 'target_node_id' in changed || 'relation_type' in changed) {
            form.setFieldValue('properties', {});
            form.setFieldValue('relation_name', undefined);
          }
        }}
      >
        <Row gutter={12}>
          <Col span={9}>
            <Form.Item name="direction" label="方向" style={{ marginBottom: 12 }}>
              <Select
                options={[
                  { value: 'outbound', label: '当前节点 → 目标节点' },
                  { value: 'inbound', label: '目标节点 → 当前节点' },
                ]}
              />
            </Form.Item>
          </Col>
          <Col span={15}>
            <Form.Item name="target_node_id" label="目标节点" rules={[{ required: true, message: '请选择目标节点' }]} style={{ marginBottom: 12 }}>
              <Select
                showSearch
                filterOption={false}
                loading={searching}
                placeholder="输入关键词检索目标节点"
                onSearch={setSearchKw}
                notFoundContent={searching ? '检索中…' : '未找到匹配节点'}
                options={targetCandidates.map((n) => ({
                  value: n.id,
                  label: `${n.name} (${labelToNameMap[n.label] || DEFAULT_LABEL_MAP[n.label] || n.label})`,
                }))}
              />
            </Form.Item>
          </Col>
        </Row>

        <Form.Item name="relation_type" label="关系类型" rules={[{ required: true, message: '请选择关系类型' }]}>
          <Select
            disabled={!targetNode}
            placeholder={targetNode ? '选择关系类型' : '请先选择目标节点'}
            options={[
              ...relOptions.map((r) => ({ value: r.code, label: r.name || r.code })),
              { value: CUSTOM_RELATION, label: '自定义关系' },
            ]}
          />
        </Form.Item>

        {relType === CUSTOM_RELATION && (
          <Form.Item name="relation_name" label="自定义关系名称" rules={[{ required: true, whitespace: true, message: '请输入关系名称' }]}>
            <Input placeholder="例如：相关检查" />
          </Form.Item>
        )}

        {!!selectedDef?.properties.length && (
          <RelationPropertyFields fields={selectedDef.properties} />
        )}
      </Form>
    </Modal>
  );
}

/**
 * 审核工作台「关联关系」后端分页紧凑表格。
 * - 按页加载关系，自动展示模板中文关系名；
 * - 完整原文引句与扩展属性收进可展开行，点击对端节点名直接钻取审核；
 * - 「+ 新建关系」改为顶部按钮弹窗（远程搜索目标节点）。
 */
export function RelationsTab({
  selectedNode,
  refreshKey,
  labelToNameMap,
  relationOptionsFor,
  openSourceView,
  onReviewNode,
  onEditRelation,
  onDeleteRelationship,
  onRelationshipCreated,
  onAiReviewRelations,
  onAiReviewSingleRelation,
}: {
  selectedNode: MergeNodeRow & Record<string, any>;
  refreshKey: number;
  labelToNameMap: Record<string, string>;
  relationOptionsFor: (source: string, target: string) => GraphRelationDefinition[];
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  onReviewNode: (nodeId: string, fallbackName?: string) => void;
  onEditRelation: (rel: KgNodeRelationshipItem) => void;
  onDeleteRelationship: (rel: KgNodeRelationshipItem) => void;
  onRelationshipCreated: () => Promise<void> | void;
  onAiReviewRelations: (opts: RelationsAiTriggerOptions) => void;
  onAiReviewSingleRelation: (rel: KgNodeRelationshipItem) => void;
}) {
  const viewKey = `${selectedNode.id}:relations`;
  const [page, setPage] = useReviewViewState(`${viewKey}:page`, 1);
  const [pageSize, setPageSize] = useReviewViewState(`${viewKey}:size`, DEFAULT_TABLE_PAGE_SIZE);
  const [scope, setScope] = useReviewViewState<'all' | 'issues' | 'literal' | 'evidence' | 'usable' | 'unsupported'>(`${viewKey}:scope`, 'all');
  const [relTypeFilter, setRelTypeFilter] = useReviewViewState<string | undefined>(`${viewKey}:type`, undefined);
  const [direction, setDirection] = useReviewViewState<KgNodeRelationshipItem['direction'] | undefined>(`${viewKey}:direction`, undefined);
  const [status, setStatus] = useReviewViewState<'active' | 'pending' | undefined>(`${viewKey}:status`, undefined);
  const [debouncedKeyword, setDebouncedKeyword] = useReviewViewState(`${viewKey}:keyword`, '');
  const [keywordInput, setKeywordInput] = useState(debouncedKeyword);
  const [loading, setLoading] = useState(true);
  const requestKey = JSON.stringify([page, pageSize, scope, relTypeFilter, direction, status, debouncedKeyword]);
  const [loaded, setLoaded] = useState<{ key: string; result: KgNodeRelationshipsPage } | null>(null);
  const data = loaded?.result;
  const [newModalOpen, setNewModalOpen] = useState(false);

  useEffect(() => {
    const next = keywordInput.trim();
    if (next === debouncedKeyword) return;
    const timer = window.setTimeout(() => {
      setDebouncedKeyword(next);
      setPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [keywordInput, debouncedKeyword, setDebouncedKeyword, setPage]);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    listKgNodeRelationships(
      selectedNode.id,
      {
        page,
        page_size: pageSize,
        scope,
        relation_type: relTypeFilter,
        direction,
        status,
        keyword: debouncedKeyword || undefined,
      },
      ctrl.signal,
    )
      .then((res) => {
        if (ctrl.signal.aborted) return;
        const lastPage = Math.max(1, Math.ceil(res.total / pageSize));
        if (page > lastPage) setPage(lastPage);
        else setLoaded({ key: requestKey, result: res });
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        setLoaded(null);
        message.error('加载关联关系失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [selectedNode.id, page, pageSize, scope, relTypeFilter, direction, status, debouncedKeyword, refreshKey, requestKey, setPage]);

  const relTypeOptions = useMemo(
    () =>
      (data?.relation_type_counts || []).map((item) => ({
        value: item.code,
        label: `${item.name} (${item.count})`,
      })),
    [data],
  );

  const pageItems = loaded?.key === requestKey ? loaded.result.items : [];
  const aiScopeLabel = `本页 (${pageItems.length} 条)`;

  const columns: ColumnsType<KgNodeRelationshipItem> = useMemo(
    () => [
      {
        title: '起点 → 关系 → 终点',
        render: (_, relation, index) => {
          const outbound = relation.direction === 'outbound';
          const other = relation.other_node;
          const otherName = other?.name || (outbound ? relation.end_node_name : relation.start_node_name) || '—';
          const otherNode = other ? (
            <Typography.Link strong onClick={() => onReviewNode(other.id, otherName)}>{otherName}</Typography.Link>
          ) : <Typography.Text>{otherName}</Typography.Text>;
          const current = <Typography.Text strong>{selectedNode.name}</Typography.Text>;
          return (
            <div>
              <Space size={6} wrap>
                {relation.citation_group != null && (
                  <Tag color="blue" bordered={false}>
                    第 {relation.citation_group} 组 · {relation.citation_position}/{relation.citation_count}
                  </Tag>
                )}
                {outbound ? current : otherNode}
                <span aria-hidden>→</span>
                <Tooltip title={relation.relation_type}>
                  <Typography.Text style={{ color: '#0E7490' }}>{relation.relation_display_name}</Typography.Text>
                </Tooltip>
                <span aria-hidden>→</span>
                {outbound ? otherNode : current}
              </Space>
              {relation.citation_group != null && (index === 0 || pageItems[index - 1]?.citation_group !== relation.citation_group) && (
                <Typography.Paragraph type="secondary" ellipsis={{ rows: 2, expandable: true, symbol: '展开' }}
                  style={{ margin: '6px 0', fontSize: 12 }}>
                  {parseRelEvidence(relation.evidence_json)?.quote || '无可展示引文'}
                </Typography.Paragraph>
              )}
              {other?.label && (
                <Space size={6} wrap style={{ display: 'flex', marginTop: 4 }}>
                  <CatPill value={other.label} labelMap={labelToNameMap} />
                  {other.code && <span className="tpl-code">{other.code}</span>}
                </Space>
              )}
            </div>
          );
        },
      },
      {
        title: '关系属性',
        width: 220,
        render: (_, r) => {
          const entries = Object.entries(r.properties || {}).filter(
            ([k, v]) => k !== 'evidence_text' && v != null && String(v).trim() !== '',
          );
          if (!entries.length) return <span style={{ color: '#94a3b8', fontSize: 12 }}>—</span>;
          return (
            <Space size={[4, 4]} wrap>
              {entries.slice(0, 3).map(([k, v]) => {
                const label = REL_PROP_SHORT[k] || k;
                const val = typeof v === 'boolean' ? (v ? '是' : '否') : String(v);
                return (
                  <span key={k} className="tpl-pill" style={{ fontSize: 11.5 }}>
                    {label}: {val.length > 18 ? `${val.slice(0, 18)}…` : val}
                  </span>
                );
              })}
              {entries.length > 3 && (
                <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>+{entries.length - 3}</Typography.Text>
              )}
            </Space>
          );
        },
      },
      {
        title: '问题 / 状态',
        width: 136,
        render: (_, r) => {
          const tags = extractIssueTags(r.issue_flags);
          return (
            <Space size={[4, 4]} wrap>
              <Tag bordered={false} color={r.status === 'pending' ? 'gold' : 'green'}>
                {r.status === 'pending' ? '待确认' : '已入图'}
              </Tag>
              {r.support_status && r.support_status !== 'LEGACY' && (
                <Tag bordered={false} color={r.support_status === 'SUPPORTED' ? 'cyan' : r.support_status === 'CONFLICTED' ? 'red' : 'orange'}>
                  {SUPPORT_LABELS[r.support_status]}
                </Tag>
              )}
              {r.status === 'active' && r.screen_reason && (
                <Tooltip title={r.screen_reason}>
                  <Tag bordered={false}>未入初筛</Tag>
                </Tooltip>
              )}
              {tags.length > 0 ? (
                tags.slice(0, 2).map((tag) => (
                  <Tooltip key={tag.key} title={tag.desc}>
                    <Tag
                      color={tag.severity === 'error' ? 'error' : 'warning'}
                      bordered={false}
                      style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}
                    >
                      {tag.label}
                    </Tag>
                  </Tooltip>
                ))
              ) : r.has_issue && r.status !== 'pending' && (
                <Tag color="warning" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}>
                  需核对
                </Tag>
              )}
            </Space>
          );
        },
      },
      {
        title: '原文',
        width: 72,
        align: 'center' as const,
        render: (_, r) => {
          const ev = parseRelEvidence(r.evidence_json);
          if (!ev || !r.doc_id) return <span style={{ color: '#cbd5e1', fontSize: 12 }}>—</span>;
          const first = ev.fragments?.[0] ?? ev;
          return (
            <Tooltip title={`${r.doc_title ? `《${r.doc_title}》` : ''}${ev.page ? `第${ev.page}页：` : ''}${ev.quote.slice(0, 80)}`}>
              <Button
                type="text"
                size="small"
                icon={<FileTextOutlined style={{ color: '#0E7490' }} />}
                onClick={() => openSourceView(r.doc_id || '', first.chunkIndex, first.quote, first.page, first.section)}
              />
            </Tooltip>
          );
        },
      },
      {
        title: '操作',
        width: 168,
        align: 'right' as const,
        render: (_, r) => (
          <Space size={2}>
            <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={() => onAiReviewSingleRelation(r)}>
              AI 核对
            </Button>
            <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={() => onEditRelation(r)}>
              编辑
            </Button>
            <Popconfirm
              title="删除此关联关系?"
              onConfirm={() => onDeleteRelationship(r)}
              okText="删除"
              okType="danger"
              cancelText="取消"
            >
              <Button type="link" danger size="small" style={{ paddingInline: 4 }}>
                删除
              </Button>
            </Popconfirm>
          </Space>
        ),
      },
    ],
    [pageItems, labelToNameMap, onAiReviewSingleRelation, onDeleteRelationship, onReviewNode, onEditRelation, openSourceView, selectedNode.name],
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {scope === 'evidence' && loaded?.key === requestKey && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          当前筛选共 {data?.total} 条关系，分为 {data?.citation_total} 组。同一文档同一位置的引文排在一起，无法定位的关系单列。每条关系仍需独立核对。
        </Typography.Text>
      )}
      {scope === 'unsupported' && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          这些关系暂不进入同步。展开后核对原文、人群、条件及等级。多条陈述只可选一条同步，其余保留在本地审核记录中。
        </Typography.Text>
      )}
      {scope === 'usable' && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          仅列出两端已入图、证据检查通过或已逐条人工确认的关系。历史未分级数据不在此列。
        </Typography.Text>
      )}
      {scope === 'literal' && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          仅列出两端已入图、引文精确对齐且同时提及两端名称或节点别名的关系。部分限定语按原文匹配，改写可能遗漏，仍需核对适用范围与方向。
        </Typography.Text>
      )}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <Space size={8} wrap>
          <Segmented
            size="small"
            value={scope}
            onChange={(val) => {
              setScope(val as 'all' | 'issues' | 'literal' | 'evidence' | 'usable' | 'unsupported');
              setPage(1);
            }}
            options={reviewScopes(data)}
          />
          {relTypeOptions.length > 0 && (
            <Select
              size="small"
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="按关系类型"
              style={{ width: 170 }}
              value={relTypeFilter}
              onChange={(val) => {
                setRelTypeFilter(val);
                setPage(1);
              }}
              options={relTypeOptions}
            />
          )}
          <Select
            size="small"
            allowClear
            showSearch={SEARCHABLE_SELECT}
            placeholder="方向"
            style={{ width: 95 }}
            value={direction}
            onChange={(value) => {
              setDirection(value);
              setPage(1);
            }}
            options={[{ value: 'outbound', label: '出向' }, { value: 'inbound', label: '入向' }]}
          />
          <Select
            size="small"
            allowClear
            showSearch={SEARCHABLE_SELECT}
            placeholder="确认状态"
            style={{ width: 112 }}
            value={status}
            onChange={(value) => {
              setStatus(value);
              setPage(1);
            }}
            options={[{ value: 'pending', label: '待确认' }, { value: 'active', label: '已确认' }]}
          />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
            placeholder="搜索对端节点、关系或依据"
            style={{ width: 220 }}
            value={keywordInput}
            onChange={(e) => setKeywordInput(e.target.value)}
          />
        </Space>

        <Space size={8} wrap>
          <Button
            size="small"
            icon={<RobotOutlined />}
            disabled={loading || keywordInput.trim() !== debouncedKeyword || !pageItems.length}
            onClick={() => onAiReviewRelations({
              targetRelIds: pageItems.map((relation) => relation.id),
              relScopeLabel: aiScopeLabel,
              relationTypeOptions: (data?.relation_type_counts || []).map((item) => ({ value: item.code, label: item.name })),
            })}
          >
            AI 审核{aiScopeLabel}
          </Button>
          <Button
            size="small"
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => setNewModalOpen(true)}
          >
            新建关系
          </Button>
        </Space>
      </div>

      <SeqTable<KgNodeRelationshipItem>
        className="borderless-table"
        size="small"
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={pageItems}
        expandable={{
          rowExpandable: (r) =>
            Boolean(parseRelEvidence(r.evidence_json)?.quote || readClaims(r.evidence_json).claims.length || Object.keys(r.properties || {}).length > 0),
          expandedRowRender: (r) => {
            const ev = parseRelEvidence(r.evidence_json);
            const otherLabel = r.other_node?.label || '';
            const sourceLabel = r.direction === 'outbound' ? selectedNode.label : otherLabel;
            const targetLabel = r.direction === 'outbound' ? otherLabel : selectedNode.label;
            const def = relationOptionsFor(sourceLabel, targetLabel).find((d) => d.code === r.relation_type);
            const fieldDefs = buildEditableRelationFields(r, def?.properties || []);
            const propNameMap = new Map(fieldDefs.map((f) => [f.code, f.name]));
            const propEntries = Object.entries(r.properties || {});
            const { claims, source } = readClaims(r.evidence_json);
            const confirmButton = (index: number) => (
              <Popconfirm
                title="已逐项核对来源和适用范围？"
                description="确认后，仅此条陈述可用于该关系。其他陈述仍可在本地查看和重新选择。"
                okText="确认该陈述"
                cancelText="取消"
                onConfirm={async () => {
                  try {
                    await confirmStatement(r, index, updateKgRelationship, onRelationshipCreated);
                    message.success('已确认该陈述');
                  } catch (err) {
                    message.error(errorText(err));
                  }
                }}
              >
                <Button size="small">确认{index ? '备选陈述 ' + index : '当前陈述'}</Button>
              </Popconfirm>
            );

            return (
              <div style={{ padding: '4px 12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                <EvidenceReview source={source} />
                {propEntries.length > 0 && (
                  <Descriptions size="small" column={2}>
                    {propEntries.map(([code, value]) => (
                      <Descriptions.Item key={code} label={propNameMap.get(code) || code}>
                        <Typography.Text style={{ whiteSpace: 'pre-wrap', fontSize: 12.5 }}>
                          {typeof value === 'boolean'
                            ? (value ? '是' : '否')
                            : typeof value === 'object'
                              ? JSON.stringify(value)
                              : String(value ?? '')}
                        </Typography.Text>
                      </Descriptions.Item>
                    ))}
                  </Descriptions>
                )}
                {ev?.quote && (ev.fragments?.length ? ev.fragments : [ev]).map((part, idx) => (
                  <div key={idx} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, fontSize: 12.5 }}>
                    <div style={{ color: '#475569', lineHeight: 1.65 }}>
                      <span style={{ fontWeight: 600, color: '#64748B' }}>
                        依据{ev.fragments?.length ? ` ${idx + 1}/${ev.fragments.length}` : ''}{r.doc_title ? `（《${r.doc_title}》${part.page ? ` · 第${part.page}页` : ''}）` : part.page ? `（第${part.page}页）` : ''}：
                      </span>
                      {part.quote}
                    </div>
                    {r.doc_id && (
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, flexShrink: 0 }}
                        onClick={() => openSourceView(r.doc_id || '', part.chunkIndex, part.quote, part.page, part.section)}
                      >
                        定位原文
                      </Button>
                    )}
                  </div>
                ))}
                {ev?.quote && r.support_status && !['SUPPORTED', 'LEGACY'].includes(r.support_status) && (
                  <div>{confirmButton(0)}</div>
                )}
                {claims.map((claim, i) => (
                  <div key={i} style={{ borderTop: '1px solid #e2e8f0', paddingTop: 8 }}>
                    <Space wrap>
                      <Tag color="gold">备选陈述 {i + 1}</Tag>
                      {claim.support_status && <Tag>{SUPPORT_LABELS[claim.support_status]}</Tag>}
                      {Object.entries(claim.properties || {}).filter(([key]) => key !== 'evidence_text').map(([key, val]) =>
                        <span key={key}>{REL_PROP_SHORT[key] || key} · {String(val)}</span>)}
                    </Space>
                    <div><EvidenceReview source={claim.span} /></div>
                    {Array.isArray(claim.flags) && claim.flags.length > 0 && (
                      <Typography.Text type="warning">
                        {claim.flags.map(flag => GRAPH_QUALITY_FLAG_LABELS[flag] || flag).join('、')}
                      </Typography.Text>
                    )}
                    <p>{claim.quote}</p>
                    <Space>
                      {claim.quote && confirmButton(i + 1)}
                      {claim.quote && (claim.span?.doc_id || r.doc_id) && (
                        <Button type="link" size="small" onClick={() =>
                          openSourceView(claim.span?.doc_id || r.doc_id || '', claim.span?.chunk_index, claim.quote || '', claim.span?.page_no)}>
                          定位原文
                        </Button>
                      )}
                    </Space>
                  </div>
                ))}
              </div>
            );
          },
        }}
        pagination={{
          current: page,
          pageSize,
          total: data?.total ?? 0,
          showSizeChanger: true,
          pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 15, 30, 50],
          showTotal: (t) => `共 ${t} 条关联关系`,
          onChange: (p, ps) => {
            setPage(pageSize === ps ? p : 1);
            setPageSize(ps);
          },
        }}
        locale={{
          emptyText: (data?.total_all ?? 0) === 0
            ? '此节点暂无挂载关联关系，可点右上角「新建关系」手动补充'
            : '当前筛选条件下暂无匹配的关联关系',
        }}
      />

      <NewRelationModal
        open={newModalOpen}
        onClose={() => setNewModalOpen(false)}
        selectedNode={selectedNode}
        labelToNameMap={labelToNameMap}
        relationOptionsFor={relationOptionsFor}
        onCreated={onRelationshipCreated}
      />
    </div>
  );
}
