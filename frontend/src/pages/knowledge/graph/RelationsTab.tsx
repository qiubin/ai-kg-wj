import { PlusOutlined } from '@ant-design/icons';
import { Button, Card, Col, Descriptions, Form, Input, Popconfirm, Row, Select, Space, Tag, Tooltip, Typography } from 'antd';
import type { FormInstance } from 'antd';
import { CatPill, CUSTOM_RELATION, relationPropertyValues, type GraphRelationDefinition, type MergeNodeRow } from './constants';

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
  handleApproveRelationship,
  handleDeleteRelationship,
  savingRelationship,
  handleAddRelationship,
}: {
  selectedNode: MergeNodeRow & Record<string, any>;
  currentRelations: any[];
  allNodes: any[];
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
  handleApproveRelationship: (rel: any) => void;
  handleDeleteRelationship: (rel: any) => void;
  savingRelationship: boolean;
  handleAddRelationship: () => void;
}) {
  return (
    <div style={{ paddingBottom: 24 }}>
      <Typography.Title level={5} style={{ margin: '0 0 14px', color: '#0F172A' }}>
        已挂载关联关系
      </Typography.Title>

      {currentRelations.length === 0 ? (
        <div style={{ background: '#F8FAFC', padding: 28, borderRadius: 10, border: '1px solid #E2E8F0', textAlign: 'center', color: '#94A3B8', fontSize: 13, marginBottom: 20 }}>
          此节点暂无挂载关联关系
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 24 }}>
          {currentRelations.map((r: any, i: number) => {
            // 端点一律按节点 id 取类：同名异类节点（头痛=Symptom+Alias
            // 两个实例）按名字查会显示错误副本的类别。
            const otherId = r.direction === 'outbound' ? r.end_node_id : r.start_node_id;
            const otherNode = allNodes.find(n => n.id === otherId);
            const otherName = otherNode?.name
              || (r.direction === 'outbound' ? r.end_node_name : r.start_node_name);
            const otherCat = otherNode?.label || '';
            const currentNodeName = selectedNode?.name || '';
            const propertyNames = new Map(definitionForRelation(r)?.properties.map(field => [field.code, field.name]));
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
                        <Typography.Text strong style={{ fontSize: 14 }}>
                          {otherName}
                        </Typography.Text>
                        {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                      </>
                    )}
                    {r.direction === 'outbound' && (
                      <Tooltip title="当前审核节点">
                        <Typography.Text strong style={{ fontSize: 14, color: '#0E7490' }}>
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
                        <Typography.Text strong style={{ fontSize: 14, color: '#0E7490' }}>
                          {currentNodeName}
                        </Typography.Text>
                      </Tooltip>
                    )}
                    {r.direction === 'outbound' && (
                      <>
                        <Typography.Text strong style={{ fontSize: 14 }}>
                          {otherName}
                        </Typography.Text>
                        {otherCat && <CatPill value={otherCat} labelMap={labelToNameMap} />}
                      </>
                    )}
                    {r.status === 'pending' && <span className="tpl-pill tpl-pill-warn">待放行</span>}
                  </Space>

                  <Space size={4}>
                    {r.status === 'pending' && (
                      <Button
                        type="link"
                        size="small"
                        onClick={() => handleApproveRelationship(r)}
                      >
                        放行
                      </Button>
                    )}
                    <Button
                      type="link"
                      size="small"
                      onClick={() => {
                        editRelForm.resetFields();
                        editRelForm.setFieldsValue({
                          relation_name: r.relation_name,
                          properties: relationPropertyValues(definitionForRelation(r)?.properties || [], r.properties),
                        });
                        setEditingRelId(r.id);
                      }}
                    >
                      {propertyNames.size > 0 ? '关系属性' : '编辑关系'}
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
