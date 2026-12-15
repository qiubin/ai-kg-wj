import { useState } from 'react';
import {
  CheckCircleOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  FileTextOutlined,
  PlusOutlined,
  RobotOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { Button, Col, Descriptions, Divider, Form, Input, Row, Segmented, Select, Space, Tag, Tooltip, Typography } from 'antd';
import type { FormInstance } from 'antd';
import { useReviewViewState } from './reviewViewState';
import type { DocumentItem } from '../../../types';
import {
  extractIssueTags,
  formatTime,
  scoreDetail,
  storedScore,
  type MergeNodeRow,
  type NodeConflictResolution,
} from './constants';

interface EvidenceSpan {
  doc_id?: string;
  doc_title?: string;
  quote?: string;
  page_no?: number;
  section_title?: string;
  section?: string;
  score?: number;
  chunk_index?: number;
  lab_sample?: { term: string; code: string };
}

interface EvidenceDoc {
  mention?: EvidenceSpan;
  lab_sample?: { term: string; code: string };
  doc_mentions?: EvidenceSpan[];
  properties?: Record<string, EvidenceSpan>;
}

const spanQuote = (s: EvidenceSpan | undefined): string => (typeof s?.quote === 'string' ? s.quote : '');
const spanPage = (s: EvidenceSpan | undefined): number | undefined => (typeof s?.page_no === 'number' ? s.page_no : undefined);
const spanSection = (s: EvidenceSpan | undefined): string => (typeof s?.section_title === 'string' ? s.section_title : '');
const spanScore = (s: EvidenceSpan | undefined): number => (typeof s?.score === 'number' ? s.score : 0);

/**
 * 审核工作台「基本信息与属性」独立子面板。
 * 将 Form.useWatch('properties', drawerForm) 隔离在此组件内部，
 * 避免属性输入框每次击键触发整个工作台和侧栏重渲染。
 */
export function NodeInfoSection({
  selectedNode,
  drawerForm,
  formName = "node-review",
  nodeTypeOptions,
  docMap,
  propLabelMap,
  openSourceView,
  onAiVerifyProperties,
  onAdoptConflict,
  adoptingConflictKey,
  onAiResolveConflicts,
  resolvingConflicts,
}: {
  selectedNode: MergeNodeRow & Record<string, any>;
  drawerForm: FormInstance;
  formName?: string;
  nodeTypeOptions: { value: string; label: string }[];
  docMap: Record<string, DocumentItem>;
  propLabelMap?: Record<string, string>;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  onAiVerifyProperties: () => void;
  onAdoptConflict: (propKey: string, value: string, sourceDocId: string, sourceLabel: string) => Promise<void> | void;
  adoptingConflictKey?: string | null;
  onAiResolveConflicts?: () => Promise<void> | void;
  resolvingConflicts?: boolean;
}) {
  const [propertyFilter, setPropertyFilter] = useReviewViewState(`${selectedNode.id}:property-filter`, '');
  const [issuesOnly, setIssuesOnly] = useReviewViewState(`${selectedNode.id}:property-issues`, false);
  const [showAiResolutions, setShowAiResolutions] = useState(false);
  const term = propertyFilter.trim().toLowerCase();
  const isPending = selectedNode.status === 'pending';
  const issueTags = extractIssueTags(selectedNode.quality_flags);
  const watchedProperties = Form.useWatch('properties', drawerForm) as { key?: string; value?: string }[] | undefined;
  const filledPropCount = Array.isArray(watchedProperties)
    ? watchedProperties.filter((p) => String(p?.key ?? '').trim() && String(p?.value ?? '').trim()).length
    : Object.values(selectedNode.properties || {}).filter((v) => String(v ?? '').trim()).length;

  let evDoc: EvidenceDoc = {};
  try {
    const parsed: unknown = JSON.parse(selectedNode.evidence_json || '');
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      evDoc = parsed as EvidenceDoc;
    }
  } catch {
    evDoc = {};
  }
  const propSpans = evDoc.properties || {};
  const mention = evDoc.mention;
  const docMentions = Array.isArray(evDoc.doc_mentions) ? evDoc.doc_mentions : [];
  const conflicts = selectedNode.conflicts && typeof selectedNode.conflicts === 'object' ? selectedNode.conflicts : {};
  const conflictEntries = Object.entries(conflicts).filter(([, opts]) => Array.isArray(opts) && opts.length >= 2);
  const conflictResolutions: Record<string, NodeConflictResolution> =
    selectedNode.conflict_resolutions && typeof selectedNode.conflict_resolutions === 'object'
      ? selectedNode.conflict_resolutions
      : {};
  const aiResolvedEntries = Object.entries(conflictResolutions).filter(
    ([propKey, res]) =>
      res
      && res.resolved_by === 'ai'
      && (res.decision === 'select' || res.decision === 'merge')
      && !(Array.isArray(conflicts[propKey]) && conflicts[propKey].length >= 2),
  );

  const currentPropValue = (propKey: string): string => {
    if (Array.isArray(watchedProperties)) {
      const hit = watchedProperties.find((item) => item?.key === propKey);
      if (hit !== undefined) return String(hit?.value ?? '');
    }
    return String(selectedNode.properties?.[propKey] ?? '');
  };

  const propDisplayName = (propKey: string): string => {
    const cn = propLabelMap?.[propKey];
    return cn && cn !== propKey ? `${cn} (${propKey})` : propKey;
  };

  const mentionSection = typeof mention?.section === 'string' ? mention.section : '';
  const mentionQuote = spanQuote(mention);
  const srcIds: string[] = Array.isArray(selectedNode.source_doc_ids) && selectedNode.source_doc_ids.length > 0
    ? selectedNode.source_doc_ids
    : (selectedNode.doc_id ? [selectedNode.doc_id] : []);
  const score = storedScore(selectedNode);
  const detail = scoreDetail(selectedNode);
  const scoreColor = score >= 60 ? 'green' : score >= 30 ? 'orange' : 'red';

  return (
    <div style={{ maxWidth: 980 }}>
      {/* 两栏基础区：左 2/3 基础字段表单，右 1/3 溯源与质量卡 */}
      <Form name={formName} layout="vertical" form={drawerForm}>
        <Row gutter={16} align="stretch">
          <Col xs={24} lg={15}>
            <div style={{ background: '#F8FAFC', padding: '16px 18px', borderRadius: 10, border: '1px solid #E2E8F0', height: '100%' }}>
              <Typography.Text strong style={{ display: 'block', marginBottom: 12, fontSize: 13.5, color: '#0F172A' }}>
                实体基础信息
              </Typography.Text>
              <Form.Item name="name" label={<span style={{ fontWeight: 500 }}>实体名称</span>} rules={[{ required: true, message: '实体名称必填' }]} style={{ marginBottom: 12 }}>
                <Input placeholder="输入实体名称" style={{ borderRadius: 8 }} />
              </Form.Item>
              <Row gutter={12}>
                <Col span={13}>
                  <Form.Item name="label" label={<span style={{ fontWeight: 500 }}>节点类别</span>} rules={[{ required: true, message: '请选择类别' }]} style={{ marginBottom: 0 }}>
                    <Select
                      placeholder="选择节点类别"
                      showSearch
                      allowClear
                      optionFilterProp="label"
                      options={nodeTypeOptions}
                    />
                  </Form.Item>
                </Col>
                <Col span={11} data-review-code>
                  <Form.Item
                    name="code"
                    label={<span style={{ fontWeight: 500 }}>标准编码</span>}
                    style={{ marginBottom: 0 }}
                    extra={
                      <span style={{ fontSize: 11.5 }}>
                        {String(selectedNode.dict_name || selectedNode.dict_code || '').trim()
                          ? `归属字典：${selectedNode.dict_name || selectedNode.dict_code}`
                          : String(selectedNode.dict_term_code || '').trim()
                            ? '已挂字典编码，清空保存将移除'
                            : '未绑定字典，编码手填'}
                      </span>
                    }
                  >
                    <Input placeholder="可选编码" style={{ borderRadius: 8 }} allowClear />
                  </Form.Item>
                </Col>
              </Row>
            </div>
          </Col>

          <Col xs={24} lg={9}>
            <div style={{ background: '#F8FAFC', padding: '16px 18px', borderRadius: 10, border: '1px solid #E2E8F0', height: '100%' }}>
              <Typography.Text strong style={{ display: 'block', marginBottom: 10, fontSize: 13.5, color: '#0F172A' }}>
                溯源与质量
              </Typography.Text>
              <Descriptions column={1} size="small" colon={false}>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>质量分</span>}>
                  <Space size={6} wrap>
                    <Tag color={scoreColor} bordered={false} style={{ borderRadius: 99, fontWeight: 600, marginInlineEnd: 0 }}>
                      {score}%
                    </Tag>
                    {detail && (
                      <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                        身份 {Math.round((detail.identity ?? 0) * 100)} · 证据 {Math.round((detail.evidence ?? 0) * 100)}
                      </Typography.Text>
                    )}
                  </Space>
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>抽取时间</span>}>
                  <span style={{ fontSize: 12.5 }}>{formatTime(selectedNode.created_at)}</span>
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>}>
                  {srcIds.length === 0 ? '—' : (
                    <Space size={[4, 4]} wrap>
                      {srcIds.map((did, idx) => (
                        <Tag
                          key={did}
                          color={idx === 0 ? 'cyan' : 'default'}
                          bordered={false}
                          style={{ borderRadius: 99, marginInlineEnd: 0, maxWidth: 210, overflow: 'hidden', textOverflow: 'ellipsis' }}
                        >
                          {docMap[did]?.filename || docMap[did]?.title || did}
                        </Tag>
                      ))}
                    </Space>
                  )}
                </Descriptions.Item>
                <Descriptions.Item label={<span style={{ color: '#64748B' }}>节点 ID</span>}>
                  <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{selectedNode.id}</Typography.Text>
                </Descriptions.Item>
              </Descriptions>
            </div>
          </Col>
        </Row>

        {(isPending || issueTags.length > 0) && (
          <div
            style={{
              marginTop: 16,
              marginBottom: 16,
              padding: '10px 14px',
              borderRadius: 8,
              background: '#fffbeb',
              border: '1px solid #fde68a',
              fontSize: 12.5,
              color: '#92400e',
            }}
          >
            <div style={{ fontWeight: 600, marginBottom: 4 }}>
              核对提醒
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              {issueTags.length > 0 ? (
                issueTags.map((tag) => (
                  <div key={tag.key}>• <b>{tag.label}</b>：{tag.desc}</div>
                ))
              ) : (
                <div>• 抽取时被标记为需核对项，核对无误后点击「保存并确认」</div>
              )}
              {selectedNode.ai_reason && (
                <div style={{ marginTop: 2 }}>• AI 预审说明：{selectedNode.ai_reason}</div>
              )}
            </div>
          </div>
        )}

        {conflictEntries.length > 0 && (
          <div style={{ background: '#FFFBEB', border: '1px solid #FDE68A', borderRadius: 10, padding: '12px 14px', marginTop: 16, marginBottom: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <Typography.Text strong style={{ color: '#B45309', fontSize: 13 }}>
                多文档属性差异（共 {conflictEntries.length} 项，可由 AI 综合内容合理性与指南完整性自动融合确认，也可手动选用）
              </Typography.Text>
              {onAiResolveConflicts && (
                <Button
                  size="small"
                  type="primary"
                  ghost
                  icon={<RobotOutlined />}
                  loading={resolvingConflicts}
                  disabled={Boolean(adoptingConflictKey)}
                  onClick={() => void onAiResolveConflicts()}
                >
                  AI 智能融合确认
                </Button>
              )}
            </div>
            <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 10 }}>
              {conflictEntries.map(([propKey, options]) => {
                const aiRes = conflictResolutions[propKey];
                const unresolvedReason = aiRes?.decision === 'unresolved' ? String(aiRes.reason || '').trim() : '';
                const recommendedDocId = aiRes?.decision === 'unresolved' ? String(aiRes.recommended_doc_id || '').trim() : '';
                return (
                  <div key={propKey} data-review-conflict={propKey} style={{ background: '#FFFFFF', borderRadius: 8, padding: '10px 12px', border: '1px solid #FDE68A' }}>
                    <Typography.Text strong style={{ fontSize: 12.5, color: '#0F172A' }}>{propDisplayName(propKey)}</Typography.Text>
                    {unresolvedReason && (
                      <div style={{ marginTop: 6, padding: '6px 10px', borderRadius: 6, background: '#FEF3C7', color: '#92400E', fontSize: 12, lineHeight: 1.5 }}>
                        <RobotOutlined style={{ marginRight: 6 }} />
                        AI 暂未自动确认（需人工裁定）：{unresolvedReason}
                      </div>
                    )}
                    <div className="kg-review-conflict-values">
                      {options.map((opt, oi) => {
                        const docLabel = `${opt.doc_year ? `${opt.doc_year} · ` : ''}${docMap[opt.doc_id]?.filename || opt.doc_title || opt.doc_id}`;
                        const isCurrent = String(opt.value || '').trim() === currentPropValue(propKey).trim();
                        const isRecommended = Boolean(recommendedDocId && opt.doc_id === recommendedDocId);
                        const actionKey = `${propKey}::${opt.doc_id || ''}`;
                        const isAdopting = adoptingConflictKey === actionKey;
                        return (
                          <div
                            key={`${propKey}-${opt.doc_id}-${oi}`}
                            style={{
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                              fontSize: 12,
                              padding: '8px 10px',
                              borderRadius: 6,
                              minWidth: 0,
                              background: isCurrent ? '#F0FDF4' : '#F8FAFC',
                              border: isCurrent ? '1px solid #BBF7D0' : '1px solid #E2E8F0',
                            }}
                          >
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, minWidth: 0 }}>
                              <div style={{ flex: 1, minWidth: 0, overflow: 'hidden' }}>
                                <Tooltip title={docLabel}>
                                  <Tag
                                    color={oi === 0 ? 'cyan' : 'default'}
                                    bordered={false}
                                    style={{
                                      borderRadius: 99,
                                      fontSize: 11,
                                      marginInlineEnd: 0,
                                      maxWidth: '100%',
                                      overflow: 'hidden',
                                      textOverflow: 'ellipsis',
                                      whiteSpace: 'nowrap',
                                      display: 'inline-block',
                                      verticalAlign: 'middle',
                                    }}
                                  >
                                    {docLabel}
                                  </Tag>
                                </Tooltip>
                              </div>
                              <Button
                                size="small"
                                type={isCurrent ? 'default' : 'primary'}
                                ghost={!isCurrent}
                                loading={isAdopting}
                                disabled={Boolean((adoptingConflictKey && !isAdopting) || resolvingConflicts)}
                                style={{ flexShrink: 0 }}
                                onClick={() => void onAdoptConflict(propKey, opt.value, opt.doc_id || '', docLabel)}
                              >
                                {isCurrent ? '确认采纳' : '采纳此值'}
                              </Button>
                            </div>
                            {(isCurrent || isRecommended) && (
                              <Space size={6} wrap>
                                {isCurrent && (
                                  <Tag color="success" icon={<CheckCircleOutlined />} bordered={false} style={{ borderRadius: 99, fontSize: 11, marginInlineEnd: 0 }}>
                                    当前默认
                                  </Tag>
                                )}
                                {isRecommended && (
                                  <Tag color="processing" icon={<RobotOutlined />} bordered={false} style={{ borderRadius: 99, fontSize: 11, marginInlineEnd: 0 }}>
                                    AI 建议参考
                                  </Tag>
                                )}
                              </Space>
                            )}
                            <div style={{ color: '#334155', whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.6 }}>{opt.value}</div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {aiResolvedEntries.length > 0 && (
          <div style={{ background: '#F0FDFA', border: '1px solid #CCFBF1', borderRadius: 10, padding: '10px 14px', marginTop: 12, marginBottom: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <Space size={6} wrap>
                <RobotOutlined style={{ color: '#0E7490' }} />
                <Typography.Text strong style={{ color: '#0F766E', fontSize: 12.5 }}>
                  AI 已自动确认 {aiResolvedEntries.length} 项多文档属性差异（综合内容合理性、完整性与指南时效性）
                </Typography.Text>
              </Space>
              <Button
                type="link"
                size="small"
                style={{ padding: 0, fontSize: 12 }}
                onClick={() => setShowAiResolutions((prev) => !prev)}
              >
                {showAiResolutions ? '收起详情' : '查看理由与各指南原值'}
              </Button>
            </div>
            {showAiResolutions && (
              <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 10 }}>
                {aiResolvedEntries.map(([propKey, res]) => {
                  const adoptedSet = new Set(res.adopted_doc_ids || []);
                  const candidates = Array.isArray(res.candidates) ? res.candidates : [];
                  return (
                    <div key={propKey} style={{ background: '#FFFFFF', borderRadius: 8, padding: '10px 12px', border: '1px solid #CCFBF1' }}>
                      <Space size={6} wrap>
                        <Typography.Text strong style={{ fontSize: 12.5, color: '#0F172A' }}>{propDisplayName(propKey)}</Typography.Text>
                        <Tag color={res.decision === 'merge' ? 'cyan' : 'green'} bordered={false} style={{ borderRadius: 99, fontSize: 11, marginInlineEnd: 0 }}>
                          {res.decision === 'merge' ? 'AI 互补融合' : 'AI 择优采纳'}
                        </Tag>
                      </Space>
                      {res.reason && (
                        <div style={{ color: '#0F766E', fontSize: 12, marginTop: 4, lineHeight: 1.55 }}>
                          裁定理由：{res.reason}
                        </div>
                      )}
                      {candidates.length > 0 && (
                        <div className="kg-review-conflict-values">
                          {candidates.map((opt, oi) => {
                            const docLabel = `${opt.doc_year ? `${opt.doc_year} · ` : ''}${docMap[opt.doc_id]?.filename || opt.doc_title || opt.doc_id}`;
                            const isAdopted = adoptedSet.has(opt.doc_id);
                            const actionKey = `${propKey}::${opt.doc_id || ''}`;
                            const isAdopting = adoptingConflictKey === actionKey;
                            return (
                              <div
                                key={`${propKey}-res-${opt.doc_id}-${oi}`}
                                style={{
                                  display: 'flex',
                                  flexDirection: 'column',
                                  gap: 6,
                                  fontSize: 12,
                                  padding: '8px 10px',
                                  borderRadius: 6,
                                  minWidth: 0,
                                  background: isAdopted ? '#F0FDF4' : '#F8FAFC',
                                  border: isAdopted ? '1px solid #BBF7D0' : '1px solid #E2E8F0',
                                }}
                              >
                                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, minWidth: 0 }}>
                                  <div style={{ flex: 1, minWidth: 0, overflow: 'hidden' }}>
                                    <Tooltip title={docLabel}>
                                      <Tag
                                        color={isAdopted ? 'cyan' : 'default'}
                                        bordered={false}
                                        style={{
                                          borderRadius: 99,
                                          fontSize: 11,
                                          marginInlineEnd: 0,
                                          maxWidth: '100%',
                                          overflow: 'hidden',
                                          textOverflow: 'ellipsis',
                                          whiteSpace: 'nowrap',
                                          display: 'inline-block',
                                          verticalAlign: 'middle',
                                        }}
                                      >
                                        {docLabel}
                                      </Tag>
                                    </Tooltip>
                                  </div>
                                  <Button
                                    size="small"
                                    type="link"
                                    loading={isAdopting}
                                    disabled={Boolean(adoptingConflictKey && !isAdopting)}
                                    style={{ flexShrink: 0, paddingInline: 4 }}
                                    onClick={() => void onAdoptConflict(propKey, opt.value, opt.doc_id || '', docLabel)}
                                  >
                                    改用此值
                                  </Button>
                                </div>
                                <div style={{ color: '#475569', whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.55 }}>{opt.value}</div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        <Divider style={{ margin: '18px 0 14px' }} />

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <Typography.Title level={5} style={{ margin: 0, color: '#0F172A' }}>
            节点属性键值对
            <Typography.Text type="secondary" style={{ fontSize: 13, fontWeight: 400, marginLeft: 8 }}>
              （已填充 {filledPropCount} 项）
            </Typography.Text>
          </Typography.Title>
          <Button size="small" icon={<RobotOutlined />} onClick={onAiVerifyProperties}>
            AI 审核属性
          </Button>
        </div>

        {(docMentions.length > 1 ? (
          <div style={{ background: '#F0FDFA', border: '1px solid #CCFBF1', borderRadius: 8, padding: '10px 14px', marginBottom: 12, fontSize: 13 }}>
            <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 6 }}>
              多文档实体出处（{docMentions.length} 篇）：
            </Typography.Text>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {docMentions.map((m, mi) => (
                <div key={`${m.doc_id || mi}-${mi}`} style={{ background: '#FFFFFF', borderRadius: 6, padding: '6px 10px', border: '1px solid #CCFBF1' }}>
                  <Space size={6} wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                    <Space size={6} wrap>
                      <Tag bordered={false} color="cyan" style={{ borderRadius: 99, fontSize: 11 }}>
                        {docMap[m.doc_id || '']?.filename || m.doc_title || m.doc_id}
                      </Tag>
                      {spanPage(m) ? <Tag bordered={false} style={{ borderRadius: 99, fontSize: 11 }}>第 {spanPage(m)} 页</Tag> : null}
                      {m.lab_sample && <Tag color="blue">标本 {m.lab_sample.term} {m.lab_sample.code}</Tag>}
                    </Space>
                    {m.doc_id && (
                      <Button
                        type="link"
                        size="small"
                        style={{ padding: 0, fontSize: 12 }}
                        onClick={() => openSourceView(
                          m.doc_id || selectedNode.doc_id || '',
                          typeof m.chunk_index === 'number' ? m.chunk_index : undefined,
                          spanQuote(m),
                          spanPage(m),
                          spanSection(m) || (typeof m.section === 'string' ? m.section : ''),
                        )}
                      >
                        定位原文
                      </Button>
                    )}
                  </Space>
                  <div style={{ marginTop: 4, color: '#0F172A', fontSize: 12, lineHeight: 1.6 }}>
                    {spanQuote(m)}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : mentionQuote ? (
          <div style={{ background: '#F0FDFA', border: '1px solid #CCFBF1', borderRadius: 8, padding: '8px 14px', marginBottom: 12, fontSize: 13 }}>
            <Space size={6} wrap style={{ justifyContent: 'space-between', width: '100%' }}>
              <Space size={6} wrap>
                <Typography.Text type="secondary">实体出处：</Typography.Text>
                {spanPage(mention) ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99 }}>第 {spanPage(mention)} 页</Tag> : null}
                {mentionSection ? <Tag bordered={false} style={{ borderRadius: 99 }}>{mentionSection}</Tag> : null}
              </Space>
              {evDoc.lab_sample && <Tag color="blue">标本 {evDoc.lab_sample.term} {evDoc.lab_sample.code}</Tag>}
              {(mention?.doc_id || selectedNode.doc_id) && (
                <Button
                  type="link"
                  size="small"
                  style={{ padding: 0, fontSize: 12 }}
                  onClick={() => openSourceView(
                    mention?.doc_id || selectedNode.doc_id || '',
                    typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                    mentionQuote,
                    spanPage(mention),
                    mentionSection,
                  )}
                >
                  定位原文
                </Button>
              )}
            </Space>
            <div style={{ marginTop: 4, color: '#0F172A', fontSize: 12.5, lineHeight: 1.6 }}>
              {mentionQuote}
            </div>
          </div>
        ) : null)}

        <Space wrap style={{ marginBottom: 12 }}>
          <Segmented
            size="small"
            value={issuesOnly ? 'issues' : 'all'}
            onChange={(value) => setIssuesOnly(value === 'issues')}
            options={[{ value: 'all', label: '全部属性' }, { value: 'issues', label: '仅看有问题' }]}
          />
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
            placeholder="搜索属性名或值"
            value={propertyFilter}
            onChange={(event) => setPropertyFilter(event.target.value)}
          />
        </Space>
        <Form.List name="properties">
          {(fields, { add, remove }) => (
            <>
              {fields.map(({ key, name, ...restField }) => {
                const propKey = watchedProperties?.[name]?.key ?? drawerForm.getFieldValue(['properties', name, 'key']);
                const propVal = watchedProperties?.[name]?.value ?? drawerForm.getFieldValue(['properties', name, 'value']);
                const span = propSpans[propKey];
                const hasValue = Boolean(String(propVal ?? '').trim());
                const cnLabel = propKey ? propLabelMap?.[propKey] : undefined;
                const hasConflict = Array.isArray(conflicts[propKey]) && conflicts[propKey].length > 1;
                const hidden = Boolean(propKey) && (
                  (issuesOnly && hasValue && Boolean(span) && !hasConflict)
                  || Boolean(term && ![propKey, cnLabel, propVal].some((value) => String(value ?? '').toLowerCase().includes(term)))
                );
                return (
                  <div
                    key={key}
                    hidden={hidden}
                    style={{
                      display: hidden ? 'none' : 'flex',
                      gap: 10,
                      marginBottom: 10,
                      alignItems: 'center',
                      background: '#F8FAFC',
                      padding: '8px 12px',
                      borderRadius: 8,
                      border: '1px solid #E2E8F0',
                    }}
                  >
                    <div style={{ width: '32%', minWidth: 160 }}>
                      <Form.Item
                        {...restField}
                        name={[name, 'key']}
                        rules={[{ required: true, message: '属性名必填' }]}
                        style={{ marginBottom: 0 }}
                      >
                        <Input placeholder="属性名 (Key)" style={{ borderRadius: 6, fontSize: 13 }} />
                      </Form.Item>
                      {cnLabel && cnLabel !== propKey && (
                        <div style={{ fontSize: 11.5, color: '#64748B', marginTop: 2, paddingLeft: 2 }}>{cnLabel}</div>
                      )}
                    </div>
                    <Form.Item
                      {...restField}
                      name={[name, 'value']}
                      style={{ flex: 1, marginBottom: 0 }}
                    >
                      <Input.TextArea autoSize={{ minRows: 1, maxRows: 4 }} placeholder="属性值 (Value)" style={{ borderRadius: 6, fontSize: 13 }} />
                    </Form.Item>
                    {hasValue ? (
                      span ? (
                        <Tooltip
                          title={
                            <div>
                              <div style={{ marginBottom: 4 }}>
                                原文依据{spanPage(span) ? `（第 ${spanPage(span)} 页${spanSection(span) ? ` · ${spanSection(span)}` : ''}）` : ''}：
                              </div>
                              <div style={{ maxWidth: 360, whiteSpace: 'pre-wrap' }}>{spanQuote(span)}</div>
                              <div style={{ marginTop: 4, opacity: 0.7 }}>对齐度 {(spanScore(span) * 100).toFixed(0)}% · 点击查看上下文</div>
                            </div>
                          }
                        >
                          <Button
                            type="text"
                            size="small"
                            icon={<FileTextOutlined style={{ color: '#0E7490' }} />}
                            style={{ padding: '4px 6px' }}
                            onClick={() => openSourceView(
                              span?.doc_id || selectedNode.doc_id || '',
                              typeof span?.chunk_index === 'number' ? span.chunk_index : undefined,
                              spanQuote(span),
                              spanPage(span),
                              spanSection(span),
                            )}
                          />
                        </Tooltip>
                      ) : (
                        <Tooltip title="无原文依据：模型改写或人工新增，建议核实">
                          <Button type="text" size="small" icon={<ExclamationCircleOutlined style={{ color: '#D97706' }} />} style={{ padding: '4px 6px' }} />
                        </Tooltip>
                      )
                    ) : <Tag bordered={false} color="gold">待补充</Tag>}
                    <Button
                      type="text"
                      danger
                      icon={<DeleteOutlined />}
                      onClick={() => remove(name)}
                      style={{ padding: '4px 8px' }}
                    />
                  </div>
                );
              })}
              <Button
                type="dashed"
                onClick={() => add()}
                block
                icon={<PlusOutlined />}
                style={{ borderRadius: 8, marginTop: 4 }}
              >
                添加自定义属性
              </Button>
            </>
          )}
        </Form.List>
      </Form>
    </div>
  );
}
