import { PlusOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Col, Collapse, Divider, Form, Input, InputNumber, Modal, Row, Select, Space, Switch, Tooltip, Typography } from 'antd';
import type { FormInstance } from 'antd';
import { RelationPropertyEditor } from './RelationPropertyEditor';

export type EditingItem = { type: 'full_node' | 'property' | 'relation'; index?: number } | null;

interface ItemModalProps {
  editingItem: EditingItem;
  open: boolean;
  itemForm: FormInstance;
  classOptions: { value: string; label: string }[];
  promptDefaults: Record<string, string>;
  relationPropertyForm: FormInstance;
  relationPropertyIndex: number | null;
  onOk: () => void;
  onCancel: () => void;
  onOpenAddProperty: () => void;
  onOpenAddRelation: () => void;
  onOpenRelationProperties: (index: number) => void;
  onSaveRelationProperties: () => void;
  onCloseRelationProperties: () => void;
}

export function ItemModal({
  editingItem,
  open,
  itemForm,
  classOptions,
  promptDefaults,
  relationPropertyForm,
  relationPropertyIndex,
  onOk,
  onCancel,
  onOpenAddProperty,
  onOpenAddRelation,
  onOpenRelationProperties,
  onSaveRelationProperties,
  onCloseRelationProperties,
}: ItemModalProps) {
  return (
    <Modal
      title={
        editingItem?.type === 'full_node' ? '编辑图谱节点标签 (查看全部)' :
        editingItem?.type === 'relation' ? '编辑关系字段' : '编辑属性字段'
      }
      open={open}
      onOk={onOk}
      onCancel={onCancel}
      width={editingItem?.type === 'full_node' ? 900 : 500}
      destroyOnClose
      okText="保存"
    >
      <Form form={itemForm} layout="vertical">
        { editingItem?.type === 'full_node' && (
          <>
            <Row gutter={16}>
              <Col span={12}>
                <Form.Item name="name" label="实体名称 (如: 疾病)" rules={[{ required: true }]}>
                  <Input placeholder="输入中文名称，无需加「 图谱模型」" />
                </Form.Item>
              </Col>
              <Col span={12}>
                <Form.Item name="code" label="实体编号 (如: Disease)" rules={[{ required: true }]}>
                  <Input placeholder="输入英文编号" />
                </Form.Item>
              </Col>
            </Row>

            <Collapse defaultActiveKey={[]} ghost style={{ marginTop: 16 }}>
              <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#1677ff' }}>节点属性</Typography.Text>} key="1" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginBottom: 16, background: '#fafafa' }}>
                <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                  <Col span={5}>名称</Col>
                  <Col span={6}>字段编号 (Code)</Col>
                  <Col span={3}>顺序</Col>
                  <Col span={5}>类型</Col>
                  <Col span={3} style={{ textAlign: 'center' }}>
                    <Tooltip title="开启后计入节点质量分的内容分母；字典/治理等可选字段可关闭">必填</Tooltip>
                  </Col>
                  <Col span={2}></Col>
                </Row>
                <Form.List name="node_properties">
                  {(fields, { remove }) => (
                    <>
                      {fields.map(({ key, name, ...restField }) => (
                        <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                          <Col span={5}>
                            <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                              <Input placeholder="属性名称" />
                            </Form.Item>
                          </Col>
                          <Col span={6}>
                            <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '编码必填' }]} style={{ marginBottom: 0 }}>
                              <Input placeholder="英文字段名" />
                            </Form.Item>
                          </Col>
                          <Col span={3}>
                            <Form.Item {...restField} name={[name, 'order']} rules={[{ required: true, message: '序号必填' }]} style={{ marginBottom: 0 }}>
                              <InputNumber min={1} placeholder="序号" style={{ width: '100%' }} />
                            </Form.Item>
                          </Col>
                          <Col span={5}>
                            <Form.Item {...restField} name={[name, 'field_type']} initialValue="string" style={{ marginBottom: 0 }}>
                              <Select style={{ width: '100%' }}>
                                <Select.Option value="string">文本</Select.Option>
                                <Select.Option value="textarea">多行文本</Select.Option>
                                <Select.Option value="select">下拉单选</Select.Option>
                                <Select.Option value="number">数字</Select.Option>
                              </Select>
                            </Form.Item>
                          </Col>
                          <Col span={3} style={{ textAlign: 'center' }}>
                            <Form.Item {...restField} name={[name, 'required']} valuePropName="checked" initialValue={true} style={{ marginBottom: 0 }}>
                              <Switch size="small" />
                            </Form.Item>
                          </Col>
                          <Col span={2} style={{ textAlign: 'center' }}>
                            <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                          </Col>
                        </Row>
                      ))}
                      <Button type="dashed" onClick={onOpenAddProperty} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                        添加节点属性
                      </Button>
                      <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 6 }}>
                        从现有属性中选择会自动回填编码/类型；输入新名称则编码留空，保存前需补齐。
                      </Typography.Text>
                    </>
                  )}
                </Form.List>
              </Collapse.Panel>

              <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#52c41a' }}>节点关系</Typography.Text>} key="2" style={{ border: '1px solid #e8e8e8', borderRadius: 8, background: '#fafafa' }}>
                <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                  <Col span={4}>名称</Col>
                  <Col span={5}>字段编号 (Code)</Col>
                  <Col span={3}>顺序</Col>
                  <Col span={7}>目标类型</Col>
                  <Col span={4}>属性</Col>
                  <Col span={1}></Col>
                </Row>
                <Form.List name="node_relations">
                  {(fields, { remove }) => (
                    <>
                      {fields.map(({ key, name, ...restField }) => (
                        <Row key={key} gutter={8} align="middle" style={{ marginBottom: 12 }}>
                          <Col span={4}>
                            <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                              <Input placeholder="关系名称" />
                            </Form.Item>
                          </Col>
                          <Col span={5}>
                            <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '编码必填' }]} style={{ marginBottom: 0 }}>
                              <Input placeholder="英文关系名" />
                            </Form.Item>
                          </Col>
                          <Col span={3}>
                            <Form.Item {...restField} name={[name, 'order']} rules={[{ required: true, message: '序号必填' }]} style={{ marginBottom: 0 }}>
                              <InputNumber min={1} placeholder="序号" style={{ width: '100%' }} />
                            </Form.Item>
                          </Col>
                          <Col span={7}>
                            <Form.Item {...restField} name={[name, 'targetClassCode']} style={{ marginBottom: 0 }}>
                              <Select
                                allowClear
                                showSearch
                                optionFilterProp="label"
                                placeholder="选择目标类型（留空=不限）"
                                options={classOptions}
                              />
                            </Form.Item>
                          </Col>
                          <Col span={4}>
                            <Button size="small" onClick={() => onOpenRelationProperties(name)}>关系属性</Button>
                          </Col>
                          <Col span={1} style={{ textAlign: 'center' }}>
                            <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                          </Col>
                        </Row>
                      ))}
                      <Button type="dashed" onClick={onOpenAddRelation} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                        添加节点关系
                      </Button>
                      <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 6 }}>
                        添加时选择目标节点类型，关系名/编码自动生成；保存前可在本行调整。
                      </Typography.Text>
                    </>
                  )}
                </Form.List>
              </Collapse.Panel>

              <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#722ed1' }}>提示词配置 (Prompt)</Typography.Text>} key="3" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginTop: 16, background: '#fafafa' }}>
                <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
                  下方已预填<b>当前生效</b>的提示词（模板未覆盖时为系统默认）。直接在此修改即可覆盖；
                  改回与默认一致则视为未覆盖（日后默认升级仍生效）。
                </Typography.Paragraph>
                <Typography.Paragraph type="secondary" style={{ marginBottom: 16, padding: '8px 12px', background: '#fff7e6', border: '1px solid #ffe7ba', borderRadius: 6 }}>
                  覆盖范围：<b>属性 / 关系抽取</b>的系统指令与抽取指令。实体识别的类型判定规则由模板结构
                  （节点类型 + 关系类型）自动生成，无需在此配置；「文档内容」「实体类型定义」「关系类型定义」
                  也由系统自动拼接，删掉也不影响。
                </Typography.Paragraph>
                <Form.Item
                  name="prompt_system"
                  label={<Space>系统指令 (System Prompt)<Button size="small" type="link" onClick={() => itemForm.setFieldValue('prompt_system', promptDefaults.graph_system ?? '')}>恢复默认</Button></Space>}
                  tooltip="定义 LLM 的角色和通用规则"
                >
                  <Input.TextArea rows={5} placeholder="留空使用系统默认" />
                </Form.Item>
                <Form.Item
                  name="prompt_instruction"
                  label={<Space>抽取指令 (Instruction)<Button size="small" type="link" onClick={() => itemForm.setFieldValue('prompt_instruction', promptDefaults.graph_instruction ?? '')}>恢复默认</Button></Space>}
                  tooltip="定义输出格式和抽取要求"
                >
                  <Input.TextArea rows={6} placeholder="留空使用系统默认" />
                </Form.Item>

                <Divider plain>Few-shot 示例</Divider>
                <Form.List name="few_shot_examples">
                  {(fields, { add, remove }) => (
                    <>
                      {fields.map(({ key, name, ...restField }) => (
                        <div key={key} style={{ marginBottom: 12, padding: 12, background: '#fff', border: '1px solid #f0f0f0', borderRadius: 6, position: 'relative' }}>
                          <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', position: 'absolute', top: 8, right: 8 }} />
                          <Form.Item {...restField} name={[name, 'input']} label="输入文档片段" style={{ marginBottom: 8 }}>
                            <Input.TextArea rows={2} placeholder="示例输入文本" />
                          </Form.Item>
                          <Form.Item {...restField} name={[name, 'output']} label="期望输出 (JSON)" style={{ marginBottom: 0 }}>
                            <Input.TextArea rows={2} placeholder='示例输出，如 {"nodes": [...], "relationships": [...]}' />
                          </Form.Item>
                        </div>
                      ))}
                      <Button type="dashed" onClick={() => add()} block icon={<PlusOutlined />} size="small">
                        添加示例
                      </Button>
                    </>
                  )}
                </Form.List>
              </Collapse.Panel>
            </Collapse>
          </>
        )}

        { (editingItem?.type === 'property' || editingItem?.type === 'relation') && (
          <>
            <Form.Item name="name" label={editingItem?.type === 'relation' ? '关系名称' : '属性名称'} rules={[{ required: true, message: '必填' }]}>
              <Input placeholder="名称" />
            </Form.Item>
            <Form.Item name="code" label="英文字段名/编号" rules={[{ required: true, message: '必填' }]}>
              <Input placeholder="code" />
            </Form.Item>
            <Row gutter={16}>
              <Col span={8}>
                <Form.Item name="order" label="顺序" rules={[{ required: true, message: '必填' }]}>
                  <InputNumber min={1} style={{ width: '100%' }} />
                </Form.Item>
              </Col>
              <Col span={16}>
                {editingItem?.type === 'relation' ? (
                  <Form.Item
                    name="targetClassCode"
                    label="目标类型"
                    tooltip="关系指向的节点类型编码，如 Symptom / Drug / Check；留空表示不限"
                  >
                    <Select
                      allowClear
                      showSearch
                      optionFilterProp="label"
                      placeholder="选择目标类型（留空=不限）"
                      options={classOptions}
                    />
                  </Form.Item>
                ) : (
                  <Row gutter={12}>
                    <Col span={16}>
                      <Form.Item name="field_type" label="类型">
                        <Select>
                          <Select.Option value="string">文本</Select.Option>
                          <Select.Option value="textarea">文本域</Select.Option>
                          <Select.Option value="select">下拉单选</Select.Option>
                          <Select.Option value="number">数字</Select.Option>
                        </Select>
                      </Form.Item>
                    </Col>
                    <Col span={8}>
                      <Form.Item name="required" label="必填" valuePropName="checked" tooltip="计入节点质量分内容分母">
                        <Switch />
                      </Form.Item>
                    </Col>
                  </Row>
                )}
              </Col>
            </Row>
            {editingItem?.type === 'relation' && (
              <>
                <Divider titlePlacement="start">关系属性</Divider>
                <RelationPropertyEditor />
              </>
            )}
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              数字越小越靠前；新增时默认接在末尾，可在此或列表里直接改。
            </Typography.Text>
          </>
        )}
      </Form>

      <Modal
        title={relationPropertyIndex === null ? '关系属性'
          : `关系属性 · ${itemForm.getFieldValue(['node_relations', relationPropertyIndex, 'name']) || '当前关系'}`}
        open={relationPropertyIndex !== null}
        forceRender
        width={640}
        onOk={onSaveRelationProperties}
        onCancel={onCloseRelationProperties}
        okText="确定"
        cancelText="取消"
      >
        <Form form={relationPropertyForm} layout="vertical">
          <RelationPropertyEditor />
        </Form>
      </Modal>
    </Modal>
  );
}
