import { DeleteOutlined, ExclamationCircleOutlined, FileTextOutlined, NodeIndexOutlined, PlusOutlined, SaveOutlined } from '@ant-design/icons';
import { Button, Col, Descriptions, Divider, Drawer, Form, Input, Row, Select, Space, Tabs, Tag, Tooltip, Typography } from 'antd';
import type { FormInstance } from 'antd';
import type { DiseaseKnowledge } from '../../../api/knowledge';
import type { DocumentItem } from '../../../types';
import { DiseaseKnowledgePanel, type DiseaseKnowledgeSection } from '../DiseaseKnowledgePanel';
import { formatTime, scoreDetail, storedScore, type MergeNodeRow } from './constants';
import { RelationsTab } from './RelationsTab';

export function NodeReviewDrawer({
  drawerOpen,
  setDrawerOpen,
  selectedNode,
  drawerTab,
  setDrawerTab,
  diseaseNodeId,
  savingDrawer,
  handleSaveOnly,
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
}: {
  drawerOpen: boolean;
  setDrawerOpen: (open: boolean) => void;
  selectedNode: (MergeNodeRow & Record<string, any>) | null;
  drawerTab: 'info' | 'relations' | DiseaseKnowledgeSection;
  setDrawerTab: (tab: 'info' | 'relations' | DiseaseKnowledgeSection) => void;
  diseaseNodeId: string | undefined;
  savingDrawer: boolean;
  handleSaveOnly: () => void;
  docMap: Record<string, DocumentItem>;
  drawerForm: FormInstance;
  nodeTypeOptions: { value: string; label: string }[];
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  currentRelations: any[];
  allNodes: any[];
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
}) {
  return (
    <Drawer
      title={
        <Space size={8}>
          <NodeIndexOutlined style={{ color: '#0E7490' }} />
          <Typography.Text strong style={{ fontSize: 16 }}>
            {diseaseNodeId ? `${selectedNode?.name ?? ''} · 病种详情` : '节点审查与修改'}
          </Typography.Text>
          {selectedNode?.is_synced ? (
            <Tag color="blue" bordered={false} style={{ borderRadius: 99 }}>已同步</Tag>
          ) : (
            <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未同步</Tag>
          )}
        </Space>
      }
      width={diseaseNodeId ? 'min(980px, 100vw)' : 800}
      placement="right"
      onClose={() => setDrawerOpen(false)}
      open={drawerOpen}
      extra={drawerTab === 'info' && (
        <Button
          type="primary"
          icon={<SaveOutlined />}
          loading={savingDrawer}
          style={{ background: '#0E7490', borderRadius: 99 }}
          onClick={handleSaveOnly}
        >
          保存
        </Button>
      )}
    >
      {selectedNode && (
        <Tabs
          activeKey={drawerTab}
          onChange={key => setDrawerTab(key as typeof drawerTab)}
          items={[
            {
              key: 'info',
              label: '基本信息与属性',
              children: (
                <div style={{ paddingBottom: 24 }}>
                  {/* Meta info card */}
                  <div style={{ background: '#F8FAFC', padding: '16px 20px', borderRadius: 12, marginBottom: 20, border: '1px solid #E2E8F0' }}>
                    <Descriptions column={2} size="small" colon={false}>
                      <Descriptions.Item label={<span style={{ color: '#64748B' }}>源文档</span>}>
                        {docMap[selectedNode.doc_id ?? '']?.filename || selectedNode.doc_id || '—'}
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
                                : '该节点类别没有绑定字典（见「模板管理 → 字典绑定」），编码手填、不挂业务码'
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
                          （已填充 {Object.values(selectedNode.properties || {}).filter(v => String(v ?? '').trim()).length} 项）
                        </Typography.Text>
                      </Typography.Title>
                    </div>

                    {(() => {
                      // 溯源数据：evidence_json 结构化格式（dict）带 properties
                      // spans；旧格式（list）或缺失时属性无依据标记。JSON 来自
                      // 本地库 evidence_json 列，parse 后按已知形状一次断言。
                      interface EvidenceSpan { quote?: string; page_no?: number; section_title?: string; section?: string; score?: number; chunk_index?: number; }
                      interface EvidenceDoc { mention?: EvidenceSpan; properties?: Record<string, EvidenceSpan>; }
                      let evDoc: EvidenceDoc = {};
                      try {
                        const parsed: unknown = JSON.parse(selectedNode.evidence_json || '');
                        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                          evDoc = parsed as EvidenceDoc;
                        }
                      } catch { evDoc = {}; }
                      const propSpans = evDoc.properties || {};
                      const mention = evDoc.mention;
                      const spanQuote = (s: EvidenceSpan | undefined): string => (typeof s?.quote === 'string' ? s.quote : '');
                      const spanPage = (s: EvidenceSpan | undefined): number | undefined => (typeof s?.page_no === 'number' ? s.page_no : undefined);
                      const spanSection = (s: EvidenceSpan | undefined): string => (typeof s?.section_title === 'string' ? s.section_title : '');
                      const spanScore = (s: EvidenceSpan | undefined): number => (typeof s?.score === 'number' ? s.score : 0);
                      const mentionSection = typeof mention?.section === 'string' ? mention.section : '';
                      const mentionQuote = spanQuote(mention);
                      return (
                        <>
                          {mentionQuote && (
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
                          )}
                          <Form.List name="properties">
                            {(fields, { add, remove }) => (
                              <>
                                {fields.map(({ key, name, ...restField }) => {
                                  const propKey = drawerForm.getFieldValue(['properties', name, 'key']);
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
                                      {String(drawerForm.getFieldValue(['properties', name, 'value']) ?? '').trim() ? (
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
                                                selectedNode.doc_id ?? '',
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
              key: 'relations',
              label: `关联关系维护 (${currentRelations.length})`,
              children: (
                <RelationsTab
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
                />
              ),
            },
            ...(diseaseNodeId ? ([
              ['related', '关联实例', diseaseKnowledge?.related.length],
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
          ]}
        />
      )}
    </Drawer>
  );
}
