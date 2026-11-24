import { PlusOutlined, RobotOutlined, SearchOutlined } from '@ant-design/icons';
import { Button, Card, Col, Descriptions, Form, Input, Popconfirm, Row, Segmented, Select, Space, Tag, Tooltip, Typography } from 'antd';
import type { FormInstance } from 'antd';
import { useMemo, useState } from 'react';
import { buildEditableRelationFields, CatPill, CUSTOM_RELATION, extractIssueTags, type GraphRelationDefinition, type MergeNodeRow } from './constants';
import type { NodeTableRow } from './nodeTableColumns';

export interface RelationsAiTriggerOptions {
  scope: 'issues' | 'all' | 'selected';
  targetRelIds?: string[];
  relScopeLabel?: string;
  relationTypeOptions?: { value: string; label: string }[];
}

export function RelationsTab({
  selectedNode,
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
  onDrillNode,
  onAiReviewRelations,
  onAiReviewSingleRelation,
}: {
  selectedNode: MergeNodeRow & Record<string, any>;
  currentRelations: any[];
  allNodes: NodeTableRow[];
  labelToNameMap: Record<string, string>;
  definitionForRelation: (relation: { start_node_id: string; end_node_id: string; relation_type: string }) => GraphRelationDefinition | undefined;
  newRelForm: FormInstance;
  newRelPropertiesForm: FormInstance;
  setNewRelPropertiesOpen: (open: boolean) => void;
  newRelTarget: any;
  newRelOptions: GraphRelationDefinition[];
  newRelDefinition: GraphRelationDefinition | undefined;
  newRelType: any;
  newRelDirection: string;
  editRelForm: FormInstance;
  setEditingRelId: (id: string) => void;
  handleDeleteRelationship: (rel: any) => void;
  savingRelationship: boolean;
  handleAddRelationship: () => void;
  onDrillNode?: (node: NodeTableRow) => void;
  onAiReviewRelations?: (opts: RelationsAiTriggerOptions) => void;
  onAiReviewSingleRelation?: (rel: any) => void;
}) {
  const [scopeFilter, setScopeFilter] = useState<'all' | 'issues'>('all');
  const [relTypeFilter, setRelTypeFilter] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState('');

  const relTypeOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const r of currentRelations) {
      const code = String(r.relation_type || '').trim();
      const name = String(r.relation_name || code).trim();
      if (code && !map.has(code)) map.set(code, name);
    }
    return [...map.entries()].map(([value, label]) => ({ value, label }));
  }, [currentRelations]);

  const enrichedRelations = useMemo(() => {
    return currentRelations
      .map((r) => {
        const issues = extractIssueTags(r.quality_flags);
        const hasIssue = r.status === 'pending' || issues.length > 0;
        return { rel: r, issues, hasIssue };
      })
      .sort((a, b) => Number(b.hasIssue) - Number(a.hasIssue));
  }, [currentRelations]);

  const issueTotal = useMemo(
    () => enrichedRelations.filter((x) => x.hasIssue).length,
    [enrichedRelations],
  );

  const visibleRelations = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return enrichedRelations.filter(({ rel, issues, hasIssue }) => {
      if (scopeFilter === 'issues' && !hasIssue) return false;
      if (relTypeFilter && rel.relation_type !== relTypeFilter) return false;
      if (kw) {
        const hay = [
          rel.start_node_name,
          rel.end_node_name,
          rel.relation_name,
          rel.relation_type,
          rel.evidence_json,
          ...issues.map((i) => i.label),
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [enrichedRelations, scopeFilter, relTypeFilter, keyword]);

  return (
    <div style={{ paddingBottom: 24 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
        <Typography.Title level={5} style={{ margin: 0, color: '#0F172A' }}>
          已挂载关联关系（{visibleRelations.length}/{currentRelations.length}）
        </Typography.Title>
        {currentRelations.length > 0 && (
          <Space size={8} wrap>
            <Segmented
              size="small"
              value={scopeFilter}
              onChange={(val) => setScopeFilter(val as 'all' | 'issues')}
              options={[
                { value: 'all', label: `全部 (${currentRelations.length})` },
                { value: 'issues', label: `仅看有问题 (${issueTotal})` },
              ]}
            />
            <Select
              size="small"
              allowClear
              placeholder="按关系类型"
              style={{ width: 150 }}
              value={relTypeFilter}
              onChange={setRelTypeFilter}
              options={relTypeOptions}
            />
            <Input
              size="small"
              allowClear
              prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
              placeholder="搜索节点或问题"
              style={{ width: 170 }}
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
            {onAiReviewRelations && (
              <Button
                size="small"
                icon={<RobotOutlined />}
                onClick={() => {
                  const hasCustomFilter = Boolean(relTypeFilter || keyword.trim());
                  if (hasCustomFilter && visibleRelations.length > 0 && visibleRelations.length <= 25) {
                    onAiReviewRelations({
                      scope: 'selected',
                      targetRelIds: visibleRelations.map((x) => x.rel.id),
                      relScopeLabel: `当前筛选 (${visibleRelations.length} 条)`,
                      relationTypeOptions: relTypeOptions,
                    });
                  } else if (scopeFilter === 'issues' || issueTotal > 0) {
                    onAiReviewRelations({
                      scope: 'issues',
                      relationTypeOptions: relTypeOptions,
                    });
                  } else {
                    onAiReviewRelations({
                      scope: 'all',
                      relationTypeOptions: relTypeOptions,
                    });
                  }
                }}
              >
                AI 审核关系
              </Button>
            )}
          </Space>
        )}
      </div>

      {visibleRelations.length === 0 ? (
        <div style={{ background: '#F8FAFC', padding: 28, borderRadius: 10, border: '1px solid #E2E8F0', textAlign: 'center', color: '#94a3b8', fontSize: 13, marginBottom: 20 }}>
          {currentRelations.length === 0 ? '此节点暂无挂载关联关系' : '当前筛选条件下没有匹配的关联关系'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 24 }}>
          {visibleRelations.map(({ rel: r, issues, hasIssue }, i: number) => {
            // 端点一律按节点 id 取类：同名异类节点（头痛=Symptom+Alias
            // 两个实例）按名字查会显示错误副本的类别。
            const otherId = r.direction === 'outbound' ? r.end_node_id : r.start_node_id;
            const otherNode = allNodes.find(n => n.id === otherId);
            const otherName = otherNode?.name
              || (r.direction === 'outbound' ? r.end_node_name : r.start_node_name);
            const otherCat = otherNode?.label || '';
            const currentNodeName = selectedNode?.name || '';
            const editableFields = buildEditableRelationFields(r, definitionForRelation(r)?.properties || []);
            const propertyNames = new Map(editableFields.map(field => [field.code, field.name]));
            const propertyEntries = Object.entries(r.properties || {});
            // 关系证据：新格式 dict {quote,page_no,section_title}，
            // 旧格式 list [quote]。显示在关系行下方。
            let relEvidence: { quote: string; page?: number } | null = null;
            try {
              const parsedRel: unknown = JSON.parse(r.evidence_json || '');
              if (parsedRel && typeof parsedRel === 'object' && !Array.isArray(parsedRel)) {
                const doc = parsedRel as { quote?: unknown; page_no?: unknown };
                if (typeof doc.quote === 'string' && doc.quote.trim()) {
                  relEvidence = {
                    quote: doc.quote,
                    page: typeof doc.page_no === 'number' ? doc.page_no : undefined,
                  };
                }
              } else if (Array.isArray(parsedRel) && typeof parsedRel[0] === 'string' && parsedRel[0].trim()) {
                relEvidence = { quote: parsedRel[0] };
              }
            } catch { relEvidence = null; }
            // 原文档名：接口按 doc_id 关联 documents 补的，证据 span 里只有章节
            const relDocTitle = typeof r.doc_title === 'string' && r.doc_title.trim() ? r.doc_title.trim() : '';

            return (
              <div
                key={r.id || i}
                style={{
                  background: '#FFFFFF',
                  padding: '14px 16px',
                  borderRadius: 10,
                  border: '1px solid #E2E8F0',
                  boxShadow: '0 1px 3px rgba(0,0,0,0.03)',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <Space size={8} wrap style={{ flex: 1 }}>
                    {r.direction === 'inbound' && (
                      <>
                        {otherNode && onDrillNode ? (
                          <Tooltip title={`点击进入「${otherName}」节点审核`}>
                            <Typography.Link strong style={{ fontSize: 14, color: '#0E7490' }} onClick={() => onDrillNode(otherNode)}>
                              {otherName}
                            </Typography.Link>
                          </Tooltip>
                        ) : (
                          <Typography.Text strong style={{ fontSize: 14 }}>
                            {otherName}
                          </Typography.Text>
                        )}
                        {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                        {otherNode?.dict_term_code && (
                          <span className="tpl-code" style={{ color: '#0e7490' }}>{otherNode.dict_term_code}</span>
                        )}
                      </>
                    )}
                    {r.direction === 'outbound' && (
                      <Tooltip title="当前审核节点">
                        <Typography.Text strong style={{ fontSize: 14, color: '#0F172A' }}>
                          {currentNodeName}
                        </Typography.Text>
                      </Tooltip>
                    )}
                    <Tooltip title={r.relation_type}>
                      <Typography.Text strong style={{ color: '#0891B2', fontSize: 13 }}>
                        —&nbsp;{r.relation_name}&nbsp;→
                      </Typography.Text>
                    </Tooltip>
                    {r.direction === 'inbound' && (
                      <Tooltip title="当前审核节点">
                        <Typography.Text strong style={{ fontSize: 14, color: '#0F172A' }}>
                          {currentNodeName}
                        </Typography.Text>
                      </Tooltip>
                    )}
                    {r.direction === 'outbound' && (
                      <>
                        {otherNode && onDrillNode ? (
                          <Tooltip title={`点击进入「${otherName}」节点审核`}>
                            <Typography.Link strong style={{ fontSize: 14, color: '#0E7490' }} onClick={() => onDrillNode(otherNode)}>
                              {otherName}
                            </Typography.Link>
                          </Tooltip>
                        ) : (
                          <Typography.Text strong style={{ fontSize: 14 }}>
                            {otherName}
                          </Typography.Text>
                        )}
                        {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                        {otherNode?.dict_term_code && (
                          <span className="tpl-code" style={{ color: '#0e7490' }}>{otherNode.dict_term_code}</span>
                        )}
                      </>
                    )}
                    {hasIssue && (issues.length > 0 ? (
                      issues.map((tag) => (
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
                    ) : (
                      <Tooltip title="该关系尚未确认，点「同步」时会自动一并确认并推送">
                        <Tag color="warning" bordered={false} style={{ borderRadius: 99, marginInlineEnd: 0, fontSize: 11.5 }}>
                          需核对
                        </Tag>
                      </Tooltip>
                    ))}
                  </Space>

                  <Space size={4}>
                    {otherNode && onDrillNode && (
                      <Button
                        type="link"
                        size="small"
                        onClick={() => onDrillNode(otherNode)}
                      >
                        审核节点
                      </Button>
                    )}
                    {onAiReviewSingleRelation && (
                      <Button
                        type="link"
                        size="small"
                        onClick={() => onAiReviewSingleRelation(r)}
                      >
                        AI 核对
                      </Button>
                    )}
                    <Button
                      type="link"
                      size="small"
                      onClick={() => setEditingRelId(r.id)}
                    >
                      编辑关系
                    </Button>
                    <Popconfirm
                      title="删除此关联关系?"
                      onConfirm={() => handleDeleteRelationship(r)}
                      okText="删除"
                      okType="danger"
                      cancelText="取消"
                    >
                      <Button type="link" danger size="small">
                        删除
                      </Button>
                    </Popconfirm>
                  </Space>
                </div>
                {propertyEntries.length > 0 && (
                  <Descriptions size="small" column={1} style={{ marginTop: 8 }}>
                    {propertyEntries.map(([code, value]) => (
                      <Descriptions.Item key={code} label={propertyNames.get(code) || code}>
                        <Typography.Text style={{ whiteSpace: 'pre-wrap' }}>
                          {typeof value === 'boolean' ? (value ? '是' : '否')
                            : typeof value === 'object' ? JSON.stringify(value) : String(value ?? '')}
                        </Typography.Text>
                      </Descriptions.Item>
                    ))}
                  </Descriptions>
                )}
              {relEvidence?.quote && (
                <div style={{ marginTop: 8, paddingTop: 8, borderTop: '1px dashed #E2E8F0' }}>
                  <Space size={6} wrap align="start">
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>依据：</Typography.Text>
                    {relDocTitle ? <Tag bordered={false} color="geekblue" style={{ borderRadius: 99, fontSize: 11 }}>《{relDocTitle}》</Tag> : null}
                    {relEvidence.page ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99, fontSize: 11 }}>第 {relEvidence.page} 页</Tag> : null}
                  </Space>
                  <Typography.Paragraph style={{ margin: '4px 0 0', fontSize: 12, color: '#475569' }} ellipsis={{ rows: 5, expandable: true, symbol: '展开' }}>
                    {relEvidence.quote}
                  </Typography.Paragraph>
                </div>
              )}
              </div>
            );
          })}
        </div>
      )}

      {/* New relationship form */}
      <Card
        size="small"
        title={<span style={{ fontSize: 13, fontWeight: 600 }}>新建关联关系</span>}
        style={{ borderRadius: 10, background: '#F8FAFC' }}
      >
        <Form
          form={newRelForm}
          layout="vertical"
          initialValues={{ direction: 'outbound' }}
          onValuesChange={changed => {
            if ('direction' in changed || 'target_node_id' in changed) {
              newRelForm.setFieldValue('relation_type', undefined);
            }
            if ('direction' in changed || 'target_node_id' in changed || 'relation_type' in changed) {
              newRelForm.setFieldValue('properties', {});
              newRelForm.setFieldValue('relation_name', undefined);
            }
          }}
        >
          <Row gutter={12}>
            <Col span={8}>
              <Form.Item name="direction" label="方向" style={{ marginBottom: 12 }}>
                <Select options={[
                  { value: 'outbound', label: `当前节点 → 目标节点` },
                  { value: 'inbound', label: `目标节点 → 当前节点` },
                ]} />
              </Form.Item>
            </Col>
            <Col span={16}>
              <Form.Item name="target_node_id" label="目标节点" rules={[{ required: true, message: '请选择目标节点' }]} style={{ marginBottom: 12 }}>
                <Select
                  placeholder="搜索并选择目标节点"
                  showSearch
                  optionFilterProp="label"
                  options={allNodes.filter(n => n.id !== selectedNode.id).map(n => ({
                    value: n.id,
                    label: `${n.name} (${labelToNameMap[n.label] || n.label})`,
                  }))}
                />
              </Form.Item>
            </Col>
          </Row>

          <Row gutter={12} align="middle">
            <Col flex="auto">
              <Form.Item name="relation_type" label="关系类型" rules={[{ required: true, message: '请选择关系类型' }]}>
                <Select
                  disabled={!newRelTarget}
                  placeholder={newRelTarget ? '选择关系类型' : '请先选择目标节点'}
                  options={[
                    ...newRelOptions.map(relation => ({ value: relation.code, label: relation.name || relation.code })),
                    { value: CUSTOM_RELATION, label: '自定义关系' },
                  ]}
                />
              </Form.Item>
            </Col>
            {!!newRelDefinition?.properties.length && (
              <Col>
                <Button onClick={() => {
                  newRelPropertiesForm.resetFields();
                  newRelPropertiesForm.setFieldValue('properties', newRelForm.getFieldValue('properties') || {});
                  setNewRelPropertiesOpen(true);
                }}>
                  关系属性
                </Button>
              </Col>
            )}
          </Row>
          {newRelType === CUSTOM_RELATION && (
            <Form.Item name="relation_name" label="关系名称" rules={[{ required: true, whitespace: true, message: '请输入关系名称' }]}>
              <Input />
            </Form.Item>
          )}

          <Button type="primary" block icon={<PlusOutlined />} style={{ background: '#0E7490', borderRadius: 8 }} loading={savingRelationship} onClick={handleAddRelationship}>
            添加关联关系
          </Button>
        </Form>
      </Card>
    </div>
  );
}
