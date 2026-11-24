import { ArrowLeftOutlined, BookOutlined, CheckCircleOutlined, CloudUploadOutlined, DeleteOutlined, ExclamationCircleOutlined, FileTextOutlined, NodeIndexOutlined, PlusOutlined, RobotOutlined, SaveOutlined } from '@ant-design/icons';
import { Button, Col, Descriptions, Divider, Drawer, Form, Input, Popconfirm, Row, Select, Space, Tabs, Tag, Tooltip, Typography, message } from 'antd';
import type { FormInstance } from 'antd';
import type { DiseaseKnowledge } from '../../../api/knowledge';
import type { DocumentItem } from '../../../types';
import { DiseaseKnowledgePanel } from '../DiseaseKnowledgePanel';
import { extractIssueTags, formatTime, scoreDetail, storedScore, type MergeNodeRow } from './constants';
import type { NodeTableRow } from './nodeTableColumns';
import { RelatedNodesTab, type RelatedNodesAiTriggerOptions } from './RelatedNodesTab';
import type { RelatedNodeEntry } from './relatedNodes';
import { RelationsTab, type RelationsAiTriggerOptions } from './RelationsTab';

export type NodeDrawerTab = 'info' | 'related_nodes' | 'relations' | 'standards' | 'rules';

export interface DrawerHistoryItem {
  nodeId: string;
  nodeName: string;
  nodeLabel?: string;
  tab: NodeDrawerTab;
}

export function NodeReviewDrawer({
  drawerOpen,
  onCloseDrawer,
  selectedNode,
  overviewOnly,
  drawerTab,
  setDrawerTab,
  drawerHistory,
  onNavigateBack,
  onDrillNode,
  relatedNodeEntries,
  diseaseNodeId,
  savingDrawer,
  handleSave,
  onSyncNode,
  syncingNode,
  onAiVerify,
  onAiReviewRelatedNodes,
  onAiReviewSingleRelatedNode,
  onAiReviewRelations,
  onAiReviewSingleRelation,
  onResolveExamBasis,
  docMap,
  drawerForm,
  nodeTypeOptions,
  openSourceView,
  currentRelations,
  allNodes,
  labelToNameMap,
  definitionForRelation,
  newRelForm,
  newRelPropertiesForm,
  setNewRelPropertiesOpen,
  newRelTarget,
  newRelOptions,
  newRelDefinition,
  newRelType,
  newRelDirection,
  editRelForm,
  setEditingRelId,
  handleDeleteRelationship,
  savingRelationship,
  handleAddRelationship,
  diseaseKnowledge,
  diseaseKnowledgeError,
  propLabelMap,
  onAdoptConflict,
  adoptingConflictKey,
}: {
  drawerOpen: boolean;
  onCloseDrawer: () => void;
  selectedNode: (MergeNodeRow & Record<string, any>) | null;
  overviewOnly: boolean;
  drawerTab: NodeDrawerTab;
  setDrawerTab: (tab: NodeDrawerTab) => void;
  drawerHistory: DrawerHistoryItem[];
  onNavigateBack: (targetIndex?: number) => void;
  onDrillNode: (node: NodeTableRow) => void;
  relatedNodeEntries: RelatedNodeEntry[];
  diseaseNodeId: string | undefined;
  savingDrawer: boolean;
  handleSave: () => void;
  onSyncNode: (nodeId: string) => void;
  syncingNode: boolean;
  onAiVerify: (node: MergeNodeRow & Record<string, any>, tab?: 'properties' | 'relations' | 'related_nodes', autoStart?: boolean) => void;
  onAiReviewRelatedNodes?: (node: MergeNodeRow & Record<string, any>, opts: RelatedNodesAiTriggerOptions) => void;
  onAiReviewSingleRelatedNode?: (node: NodeTableRow) => void;
  onAiReviewRelations?: (node: MergeNodeRow & Record<string, any>, opts: RelationsAiTriggerOptions) => void;
  onAiReviewSingleRelation?: (node: MergeNodeRow & Record<string, any>, rel: any) => void;
  onResolveExamBasis: (node: MergeNodeRow & Record<string, any>) => void;
  docMap: Record<string, DocumentItem>;
  drawerForm: FormInstance;
  nodeTypeOptions: { value: string; label: string }[];
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  currentRelations: any[];
  allNodes: NodeTableRow[];
  labelToNameMap: Record<string, string>;
  definitionForRelation: (relation: { start_node_id: string; end_node_id: string; relation_type: string }) => any;
  newRelForm: FormInstance;
  newRelPropertiesForm: FormInstance;
  setNewRelPropertiesOpen: (open: boolean) => void;
  newRelTarget: any;
  newRelOptions: any[];
  newRelDefinition: any;
  newRelType: any;
  newRelDirection: string;
  editRelForm: FormInstance;
  setEditingRelId: (id: string) => void;
  handleDeleteRelationship: (rel: any) => void;
  savingRelationship: boolean;
  handleAddRelationship: () => void;
  diseaseKnowledge: DiseaseKnowledge | null;
  diseaseKnowledgeError: string | null;
  propLabelMap?: Record<string, string>;
  onAdoptConflict?: (propKey: string, value: string, sourceDocId: string, sourceLabel: string) => Promise<void> | void;
  adoptingConflictKey?: string | null;
}) {
  const isPending = selectedNode?.status === 'pending';
  const canResolveExamBasis = selectedNode?.label === 'ExamBasis' && !selectedNode?.dict_term_code;
  const issueTags = extractIssueTags(selectedNode?.quality_flags);
  const issueRelCount = currentRelations.filter(
    (r) => r.status === 'pending' || extractIssueTags(r.quality_flags).length > 0,
  ).length;
  const relatedIssueCount = relatedNodeEntries.filter((entry) => entry.hasAnyIssue).length;
  const isDrilledIn = drawerHistory.length > 0;
  const previousItem = isDrilledIn ? drawerHistory[drawerHistory.length - 1] : null;
  const watchedProperties = Form.useWatch('properties', drawerForm) as { key?: string; value?: string }[] | undefined;
  const filledPropCount = Array.isArray(watchedProperties)
    ? watchedProperties.filter((p) => String(p?.key ?? '').trim() && String(p?.value ?? '').trim()).length
    : Object.values(selectedNode?.properties || {}).filter((v) => String(v ?? '').trim()).length;

  return (
    <Drawer
      title={
        <Space size={8} wrap>
          {previousItem && (
            <Tooltip title={`返回「${previousItem.nodeName}」`}>
              <Button
                size="small"
                icon={<ArrowLeftOutlined />}
                onClick={() => onNavigateBack()}
              >
                返回
              </Button>
            </Tooltip>
          )}
          <NodeIndexOutlined style={{ color: '#0E7490' }} />
          <Typography.Text strong style={{ fontSize: 16 }}>
            {selectedNode?.name ? `${selectedNode.name}${diseaseNodeId ? ' · 病种审核' : ' · 节点审核'}` : '节点审核'}
          </Typography.Text>
          {overviewOnly ? (
            <span className="tpl-pill">{selectedNode?.dict_term_code}</span>
          ) : selectedNode?.is_synced ? (
            <span className="tpl-pill tpl-pill-teal">已同步</span>
          ) : (
            <span className="tpl-pill">待同步</span>
          )}
          {!overviewOnly && issueTags.slice(0, 3).map((tag) => (
            <Tooltip key={tag.key} title={tag.desc}>
              <Tag color={tag.severity === 'error' ? 'error' : 'warning'} bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0 }}>
                {tag.label}
              </Tag>
            </Tooltip>
          ))}
        </Space>
      }
      width={diseaseNodeId ? 'min(980px, 100vw)' : 'min(880px, 100vw)'}
      placement="right"
      onClose={onCloseDrawer}
      open={drawerOpen}
      extra={!overviewOnly && selectedNode && (
        <Space size={8}>
          <Button
            icon={<RobotOutlined />}
            onClick={() =>
              onAiVerify(
                selectedNode,
                drawerTab === 'relations'
                  ? 'relations'
                  : drawerTab === 'related_nodes'
                    ? 'related_nodes'
                    : 'properties',
                false,
              )
            }
          >
            AI 审核
          </Button>
          {canResolveExamBasis && (
            <Button icon={<BookOutlined />} onClick={() => onResolveExamBasis(selectedNode)}>
              补字典
            </Button>
          )}
          {drawerTab === 'info' && (
            <Button
              type="primary"
              icon={<SaveOutlined />}
              loading={savingDrawer}
              onClick={handleSave}
            >
              {isDrilledIn ? '保存并返回' : '保存'}
            </Button>
          )}
          <Popconfirm
            title={`同步「${selectedNode.name}」到 CDSS？`}
            description="将直接确认并同步该节点、关联关系，以及对应病种的依据标准与组合规则"
            okText="确认同步"
            cancelText="取消"
            onConfirm={() => onSyncNode(selectedNode.id)}
          >
            <Button
              type={drawerTab === 'info' ? 'default' : 'primary'}
              icon={<CloudUploadOutlined />}
              loading={syncingNode}
            >
              同步
            </Button>
          </Popconfirm>
        </Space>
      )}
    >
      {selectedNode && (
        <>
          {isDrilledIn && (
            <div
              style={{
                marginBottom: 12,
                padding: '7px 12px',
                borderRadius: 8,
                background: '#F0FDFA',
                border: '1px solid #CCFBF1',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                fontSize: 12.5,
              }}
            >
              <Space size={6} wrap>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>钻取路径：</Typography.Text>
                {drawerHistory.map((item, idx) => (
                  <Space key={`${item.nodeId}-${idx}`} size={6}>
                    <Typography.Link
                      style={{ fontSize: 12.5, color: '#0E7490' }}
                      onClick={() => onNavigateBack(idx)}
                    >
                      {item.nodeName}
                    </Typography.Link>
                    <Typography.Text type="secondary">/</Typography.Text>
                  </Space>
                ))}
                <Typography.Text strong style={{ fontSize: 12.5, color: '#0F172A' }}>
                  {selectedNode.name}
                </Typography.Text>
              </Space>
              {previousItem && (
                <Button
                  type="link"
                  size="small"
                  icon={<ArrowLeftOutlined />}
                  style={{ padding: 0, height: 'auto', fontSize: 12.5 }}
                  onClick={() => onNavigateBack()}
                >
                  返回「{previousItem.nodeName}」
                </Button>
              )}
            </div>
          )}
          <Tabs
          activeKey={drawerTab}
          onChange={key => setDrawerTab(key as typeof drawerTab)}
          items={[
            {
              key: 'info',
              label: '基本信息与属性',
              children: (
                <div style={{ paddingBottom: 24 }}>
                  {(isPending || issueTags.length > 0) && (
                    <div
                      style={{
                        marginBottom: 14,
                        padding: '10px 14px',
                        borderRadius: 8,
                        background: '#fffbeb',
                        border: '1px solid #fde68a',
                        fontSize: 12.5,
                        color: '#92400e',
                      }}
                    >
                      <div style={{ fontWeight: 600, marginBottom: 4 }}>
                        标记问题提醒（保存即确认，点「同步」可直接一并推送至 CDSS）
                      </div>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                        {issueTags.length > 0 ? (
                          issueTags.map((tag) => (
                            <div key={tag.key}>• <b>{tag.label}</b>：{tag.desc}</div>
                          ))
                        ) : (
                          <div>• 抽取时被标记为需核对项，核对无误后可直接保存或同步</div>
                        )}
                        {selectedNode.ai_reason && (
                          <div style={{ marginTop: 2 }}>• AI 预审说明：{selectedNode.ai_reason}</div>
                        )}
                      </div>
                    </div>
                  )}
                  {/* Meta info card */}
                  <div style={{ background: '#F8FAFC', padding: '16px 20px', borderRadius: 12, marginBottom: 20, border: '1px solid #E2E8F0' }}>
                    <Descriptions column={2} size="small" colon={false}>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>} span={2}>
                        {(() => {
                          const srcIds: string[] = Array.isArray(selectedNode.source_doc_ids) && selectedNode.source_doc_ids.length > 0
                            ? selectedNode.source_doc_ids
                            : (selectedNode.doc_id ? [selectedNode.doc_id] : []);
                          if (srcIds.length === 0) return '—';
                          return (
                            <Space size={[6, 6]} wrap>
                              {srcIds.map((did, idx) => (
                                <Tag
                                  key={did}
                                  color={idx === 0 ? 'cyan' : 'default'}
                                  bordered={false}
                                  style={{ borderRadius: 99, marginInlineEnd: 0 }}
                                >
                                  {docMap[did]?.filename || docMap[did]?.title || did}
                                </Tag>
                              ))}
                            </Space>
                          );
                        })()}
                      </Descriptions.Item>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>抽取时间</span>}>
                        {formatTime(selectedNode.created_at)}
                      </Descriptions.Item>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>质量分</span>}>
                        {(() => {
                          const score = storedScore(selectedNode);
                          const d = scoreDetail(selectedNode);
                          const color = score >= 60 ? 'green' : score >= 30 ? 'orange' : 'red';
                          return (
                            <Space size={6} wrap>
                              <Tooltip title={score >= 60 ? '抽取可信' : score >= 30 ? '信息待补' : '缺依据，建议核对原文'}>
                                <Tag color={color} bordered={false} style={{ borderRadius: 99, fontWeight: 600, marginInlineEnd: 0 }}>{score}%</Tag>
                              </Tooltip>
                              {d && (
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                  身份 {Math.round((d.identity ?? 0) * 100)} · 内容 {d.content === null || d.content === undefined ? '不适用' : `${d.content_filled ?? 0}/${d.content_expected ?? 0}`} · 证据 {Math.round((d.evidence ?? 0) * 100)}
                                </Typography.Text>
                              )}
                            </Space>
                          );
                        })()}
                      </Descriptions.Item>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>同步状态</span>}>
                        {selectedNode.is_synced ? <Tag color="blue">已同步</Tag> : <Tag color="default">未同步</Tag>}
                      </Descriptions.Item>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>节点 ID</span>}>
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>{selectedNode.id}</Typography.Text>
                      </Descriptions.Item>
                    </Descriptions>
                  </div>

                  <Form layout="vertical" form={drawerForm}>
                    <Typography.Title level={5} style={{ margin: '0 0 14px', color: '#0F172A' }}>
                      实体信息
                    </Typography.Title>
                    
                    <Form.Item name="name" label={<span style={{ fontWeight: 600 }}>实体名称</span>} rules={[{ required: true, message: '实体名称必填' }]}>
                      <Input placeholder="输入实体名称" style={{ borderRadius: 8 }} />
                    </Form.Item>

                    <Row gutter={16}>
                      <Col span={14}>
                        <Form.Item name="label" label={<span style={{ fontWeight: 600 }}>节点类别</span>} rules={[{ required: true, message: '请选择类别' }]}>
                          <Select
                            placeholder="选择节点类别"
                            showSearch
                            allowClear
                            options={nodeTypeOptions}
                          />
                        </Form.Item>
                      </Col>
                      <Col span={10}>
                        <Form.Item
                          name="code"
                          label={<span style={{ fontWeight: 500 }}>编码 (Code)</span>}
                          extra={
                            String(selectedNode.dict_name || selectedNode.dict_code || '').trim()
                              ? `归属字典：${selectedNode.dict_name || selectedNode.dict_code}。改编码保存后，字典身份按「节点类别 → 字典」绑定重新判定；清空则一并移除。`
                              : String(selectedNode.dict_term_code || '').trim()
                                ? '已自动回填字典标准编码，清空后保存将移除编码'
                                : '该节点类别没有绑定字典（见「字典管理 → 字典绑定」），编码手填、不挂业务码'
                          }
                        >
                          <Input placeholder="可选编码" style={{ borderRadius: 8 }} allowClear />
                        </Form.Item>
                      </Col>
                    </Row>

                    <Divider style={{ margin: '20px 0 16px' }} />

                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                      <Typography.Title level={5} style={{ margin: 0, color: '#0F172A' }}>
                        节点属性键值对
                        <Typography.Text type="secondary" style={{ fontSize: 13, fontWeight: 400, marginLeft: 8 }}>
                          （已填充 {filledPropCount} 项）
                        </Typography.Text>
                      </Typography.Title>
                      {!overviewOnly && (
                        <Button
                          size="small"
                          icon={<RobotOutlined />}
                          onClick={() => onAiVerify(selectedNode, 'properties', true)}
                        >
                          AI 审核属性
                        </Button>
                      )}
                    </div>

                    {(() => {
                      // 溯源数据：evidence_json 结构化格式（dict）带 properties
                      // spans；旧格式（list）或缺失时属性无依据标记。JSON 来自
                      // 本地库 evidence_json 列，parse 后按已知形状一次断言。
                      interface EvidenceSpan { doc_id?: string; doc_title?: string; quote?: string; page_no?: number; section_title?: string; section?: string; score?: number; chunk_index?: number; }
                      interface EvidenceDoc { mention?: EvidenceSpan; doc_mentions?: EvidenceSpan[]; properties?: Record<string, EvidenceSpan>; }
                      let evDoc: EvidenceDoc = {};
                      try {
                        const parsed: unknown = JSON.parse(selectedNode.evidence_json || '');
                        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                          evDoc = parsed as EvidenceDoc;
                        }
                      } catch { evDoc = {}; }
                      const propSpans = evDoc.properties || {};
                      const mention = evDoc.mention;
                      const docMentions = Array.isArray(evDoc.doc_mentions) ? evDoc.doc_mentions : [];
                      const conflicts = selectedNode.conflicts && typeof selectedNode.conflicts === 'object' ? selectedNode.conflicts : {};
                      const conflictEntries = Object.entries(conflicts).filter(([, opts]) => Array.isArray(opts) && opts.length >= 2);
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
                      const applyConflictValue = (propKey: string, val: string, sourceDocId: string, sourceLabel: string) => {
                        if (onAdoptConflict) {
                          void onAdoptConflict(propKey, val, sourceDocId, sourceLabel);
                          return;
                        }
                        const curr: { key?: string; value?: string }[] = drawerForm.getFieldValue('properties') || [];
                        const idx = curr.findIndex(item => item?.key === propKey);
                        const next = [...curr];
                        if (idx >= 0) {
                          next[idx] = { ...next[idx], value: val };
                        } else {
                          next.push({ key: propKey, value: val });
                        }
                        drawerForm.setFieldsValue({ properties: next });
                        message.success(`已采纳「${sourceLabel}」的「${propLabelMap?.[propKey] || propKey}」，请点击右上角「保存」生效`);
                      };
                      const spanQuote = (s: EvidenceSpan | undefined): string => (typeof s?.quote === 'string' ? s.quote : '');
                      const spanPage = (s: EvidenceSpan | undefined): number | undefined => (typeof s?.page_no === 'number' ? s.page_no : undefined);
                      const spanSection = (s: EvidenceSpan | undefined): string => (typeof s?.section_title === 'string' ? s.section_title : '');
                      const spanScore = (s: EvidenceSpan | undefined): number => (typeof s?.score === 'number' ? s.score : 0);
                      const mentionSection = typeof mention?.section === 'string' ? mention.section : '';
                      const mentionQuote = spanQuote(mention);
                      return (
                        <>
                          {conflictEntries.length > 0 && (
                            <div style={{ background: '#FFFBEB', border: '1px solid #FDE68A', borderRadius: 10, padding: '12px 14px', marginBottom: 14 }}>
                              <Typography.Text strong style={{ color: '#B45309', fontSize: 13 }}>
                                多文档属性差异（共 {conflictEntries.length} 项，默认按最新指南优先；点击「确认采纳 / 采纳此值」即保存并消除此项差异）
                              </Typography.Text>
                              <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 10 }}>
                                {conflictEntries.map(([propKey, options]) => (
                                  <div key={propKey} style={{ background: '#FFFFFF', borderRadius: 8, padding: '10px 12px', border: '1px solid #FDE68A' }}>
                                    <Typography.Text strong style={{ fontSize: 12.5, color: '#0F172A' }}>{propDisplayName(propKey)}</Typography.Text>
                                    <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 8 }}>
                                      {options.map((opt, oi) => {
                                        const docLabel = `${opt.doc_year ? `${opt.doc_year} · ` : ''}${docMap[opt.doc_id]?.filename || opt.doc_title || opt.doc_id}`;
                                        const isCurrent = String(opt.value || '').trim() === currentPropValue(propKey).trim();
                                        const actionKey = `${propKey}::${opt.doc_id || ''}`;
                                        const isAdopting = adoptingConflictKey === actionKey;
                                        return (
                                          <div
                                            key={`${propKey}-${opt.doc_id}-${oi}`}
                                            style={{
                                              display: 'flex',
                                              justifyContent: 'space-between',
                                              alignItems: 'flex-start',
                                              gap: 10,
                                              fontSize: 12,
                                              padding: '8px 10px',
                                              borderRadius: 6,
                                              background: isCurrent ? '#F0FDF4' : '#F8FAFC',
                                              border: isCurrent ? '1px solid #BBF7D0' : '1px solid #E2E8F0',
                                            }}
                                          >
                                            <div style={{ flex: 1, minWidth: 0 }}>
                                              <Space size={6} wrap>
                                                <Tag color={oi === 0 ? 'cyan' : 'default'} bordered={false} style={{ borderRadius: 99, fontSize: 11, marginInlineEnd: 0 }}>
                                                  {docLabel}
                                                </Tag>
                                                {isCurrent && (
                                                  <Tag color="success" icon={<CheckCircleOutlined />} bordered={false} style={{ borderRadius: 99, fontSize: 11, marginInlineEnd: 0 }}>
                                                    当前默认
                                                  </Tag>
                                                )}
                                              </Space>
                                              <div style={{ color: '#334155', marginTop: 4, whiteSpace: 'pre-wrap' }}>{opt.value}</div>
                                            </div>
                                            <Button
                                              size="small"
                                              type={isCurrent ? 'default' : 'primary'}
                                              ghost={!isCurrent}
                                              loading={isAdopting}
                                              disabled={Boolean(adoptingConflictKey && !isAdopting)}
                                              style={{ flexShrink: 0 }}
                                              onClick={() => applyConflictValue(propKey, opt.value, opt.doc_id || '', docLabel)}
                                            >
                                              {isCurrent ? '确认采纳' : '采纳此值'}
                                            </Button>
                                          </div>
                                        );
                                      })}
                                    </div>
                                  </div>
                                ))}
                              </div>
                            </div>
                          )}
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
                                    <Typography.Paragraph style={{ margin: '4px 0 0', color: '#0F172A', fontSize: 12 }} ellipsis={{ rows: 3, expandable: true, symbol: '展开' }}>
                                      {spanQuote(m)}
                                    </Typography.Paragraph>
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
                              </Space>
                              <Typography.Paragraph style={{ margin: '6px 0 0', color: '#0F172A' }} ellipsis={{ rows: 6, expandable: true, symbol: '展开' }}>
                                {mentionQuote}
                              </Typography.Paragraph>
                            </div>
                          ) : null)}
                          <Form.List name="properties">
                            {(fields, { add, remove }) => (
                              <>
                                {fields.map(({ key, name, ...restField }) => {
                                  const propKey = watchedProperties?.[name]?.key ?? drawerForm.getFieldValue(['properties', name, 'key']);
                                  const propVal = watchedProperties?.[name]?.value ?? drawerForm.getFieldValue(['properties', name, 'value']);
                                  const span = propSpans[propKey];
                                  return (
                                    <div
                                      key={key}
                                      style={{
                                        display: 'flex',
                                        gap: 12,
                                        marginBottom: 12,
                                        alignItems: 'center',
                                        background: '#F8FAFC',
                                        padding: '10px 14px',
                                        borderRadius: 8,
                                        border: '1px solid #E2E8F0',
                                      }}
                                    >
                                      <Form.Item
                                        {...restField}
                                        name={[name, 'key']}
                                        rules={[{ required: true, message: '属性名必填' }]}
                                        style={{ width: '35%', marginBottom: 0 }}
                                      >
                                        <Input placeholder="属性名 (Key)" style={{ borderRadius: 6, fontSize: 13 }} />
                                      </Form.Item>
                                      <Form.Item
                                        {...restField}
                                        name={[name, 'value']}
                                        style={{ flex: 1, marginBottom: 0 }}
                                      >
                                        <Input.TextArea autoSize={{ minRows: 1, maxRows: 3 }} placeholder="属性值 (Value)" style={{ borderRadius: 6, fontSize: 13 }} />
                                      </Form.Item>
                                      {String(propVal ?? '').trim() ? (
                                        span ? (
                                          <Tooltip title={
                                            <div>
                                              <div style={{ marginBottom: 4 }}>原文依据{spanPage(span) ? `（第 ${spanPage(span)} 页${spanSection(span) ? ` · ${spanSection(span)}` : ''}）` : ''}：</div>
                                              <div style={{ maxWidth: 360, whiteSpace: 'pre-wrap' }}>{spanQuote(span)}</div>
                                              <div style={{ marginTop: 4, opacity: 0.7 }}>对齐度 {(spanScore(span) * 100).toFixed(0)}% · 点击图标查看原文上下文</div>
                                            </div>
                                          }>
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
                                          <Tooltip title="无原文依据：模型改写或人工新增，建议人工核实">
                                            <Button type="text" size="small" icon={<ExclamationCircleOutlined style={{ color: '#D97706' }} />} style={{ padding: '4px 6px' }} />
                                          </Tooltip>
                                        )
                                      ) : null}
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
                                  style={{ borderRadius: 8, marginTop: 6 }}
                                >
                                  添加自定义属性
                                </Button>
                              </>
                            )}
                          </Form.List>
                        </>
                      );
                    })()}
                  </Form>
                </div>
              ),
            },
            {
              key: 'related_nodes',
              label: relatedIssueCount > 0
                ? `关联节点 (${relatedNodeEntries.length} · ${relatedIssueCount}问题)`
                : `关联节点 (${relatedNodeEntries.length})`,
              children: (
                <RelatedNodesTab
                  key={selectedNode.id}
                  selectedNodeName={selectedNode.name || ''}
                  entries={relatedNodeEntries}
                  docMap={docMap}
                  labelToNameMap={labelToNameMap}
                  overviewOnly={overviewOnly}
                  openSourceView={openSourceView}
                  onDrillNode={onDrillNode}
                  onResolveExamBasis={onResolveExamBasis}
                  onAiReviewRelatedNodes={
                    !overviewOnly && onAiReviewRelatedNodes
                      ? (opts) => onAiReviewRelatedNodes(selectedNode, opts)
                      : undefined
                  }
                  onAiReviewSingleNode={
                    !overviewOnly && onAiReviewSingleRelatedNode
                      ? (node) => onAiReviewSingleRelatedNode(node)
                      : undefined
                  }
                />
              ),
            },
            {
              key: 'relations',
              label: issueRelCount > 0
                ? `关联关系维护 (${currentRelations.length} · ${issueRelCount}问题)`
                : `关联关系维护 (${currentRelations.length})`,
              children: (
                <RelationsTab
                  key={selectedNode.id}
                  selectedNode={selectedNode}
                  currentRelations={currentRelations}
                  allNodes={allNodes}
                  labelToNameMap={labelToNameMap}
                  definitionForRelation={definitionForRelation}
                  newRelForm={newRelForm}
                  newRelPropertiesForm={newRelPropertiesForm}
                  setNewRelPropertiesOpen={setNewRelPropertiesOpen}
                  newRelTarget={newRelTarget}
                  newRelOptions={newRelOptions}
                  newRelDefinition={newRelDefinition}
                  newRelType={newRelType}
                  newRelDirection={newRelDirection}
                  editRelForm={editRelForm}
                  setEditingRelId={setEditingRelId}
                  handleDeleteRelationship={handleDeleteRelationship}
                  savingRelationship={savingRelationship}
                  handleAddRelationship={handleAddRelationship}
                  onDrillNode={onDrillNode}
                  onAiReviewRelations={
                    !overviewOnly && onAiReviewRelations
                      ? (opts) => onAiReviewRelations(selectedNode, opts)
                      : undefined
                  }
                  onAiReviewSingleRelation={
                    !overviewOnly && onAiReviewSingleRelation
                      ? (rel) => onAiReviewSingleRelation(selectedNode, rel)
                      : undefined
                  }
                />
              ),
            },
            ...(diseaseNodeId ? ([
              ['standards', '单项标准', diseaseKnowledge?.standards.length],
              ['rules', '组合规则', diseaseKnowledge?.rules.length],
            ] as const).map(([section, label, count]) => ({
              key: section,
              label: count === undefined ? label : `${label} (${count})`,
              children: (
                <DiseaseKnowledgePanel
                  section={section}
                  data={diseaseKnowledge}
                  error={diseaseKnowledgeError}
                  documentName={id => id ? docMap[id]?.filename : undefined}
                  labelNames={labelToNameMap}
                  openSource={openSourceView}
                />
              ),
            })) : []),
          ].filter(item => !overviewOnly || (item.key !== 'info' && item.key !== 'relations'))}
        />
        </>
      )}
    </Drawer>
  );
}
