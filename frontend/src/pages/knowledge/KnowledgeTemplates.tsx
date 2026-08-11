import { PlusOutlined, SearchOutlined, EditOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Col, Input, Row, Space, Typography, message, Modal, Form, Select, InputNumber, Tree as AntTree, Collapse, Checkbox, Divider } from 'antd';
import * as echarts from 'echarts';
import { useEffect, useRef, useState } from 'react';
import { listKnowledgeTemplates, saveKnowledgeTemplate, updateKnowledgeTemplate, deleteKnowledgeTemplate } from '../../api/knowledge';

interface PropertyItem {
  id: string;
  label: string;
  type?: string;
  dictName?: string;
}

interface CatalogItem {
  id: string;
  label: string;
  required?: boolean;
}

export function KnowledgeTemplates() {
  const [templates, setTemplates] = useState<any[]>([]);
  const [selectedTemplate, setSelectedTemplate] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  
  const [isAddModalOpen, setIsAddModalOpen] = useState(false);
  const [isBasicEditModalOpen, setIsBasicEditModalOpen] = useState(false);
  const [isEditModalOpen, setIsEditModalOpen] = useState(false);
  const [isSmallModalOpen, setIsSmallModalOpen] = useState(false);
  const [smallModalData, setSmallModalData] = useState<{type: 'property'|'catalog', index: number} | null>(null);

  const [queryName, setQueryName] = useState('');
  
  const [addForm] = Form.useForm();
  const [basicEditForm] = Form.useForm();
  const [editForm] = Form.useForm();
  const [smallForm] = Form.useForm();

  const chartRef = useRef<HTMLDivElement>(null);
  const chartInstance = useRef<echarts.ECharts | null>(null);

  async function fetchTemplates() {
    setLoading(true);
    try {
      const data = await listKnowledgeTemplates('knowledge');
      setTemplates(data);
      if (data.length > 0) {
        if (selectedTemplate) {
          const stillExists = data.find(d => d.id === selectedTemplate.id);
          setSelectedTemplate(stillExists || data[0]);
        } else {
          setSelectedTemplate(data[0]);
        }
      } else {
        setSelectedTemplate(null);
      }
    } catch (error) {
      message.error('加载模板失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchTemplates();
  }, []);

  const filteredTemplates = templates.filter(t => !queryName || t.name.includes(queryName));

  const treeData = [
    {
      title: <span style={{ fontWeight: 600, color: '#0F172A' }}>知识结构模板</span>,
      key: 'root_category',
      selectable: false, // Parent category should not be selectable
      children: filteredTemplates.map(t => ({
        title: t.name,
        key: t.id,
        isLeaf: true,
        template: t
      }))
    }
  ];

  // ECharts Tree rendering
  useEffect(() => {
    if (!chartRef.current || !selectedTemplate) return;

    if (chartInstance.current) {
      chartInstance.current.dispose();
    }
    
    chartInstance.current = echarts.init(chartRef.current);

    const payload = selectedTemplate.payload || {};
    const properties: PropertyItem[] = payload.properties || [];
    const catalog: CatalogItem[] = payload.catalog || [];
    const rootName = selectedTemplate.name || '未命名知识';

    const eTreeData = {
      name: rootName,
      id: 'root',
      symbolSize: 80,
      itemStyle: { color: '#ee6666', borderColor: '#ea5455', borderWidth: 2, shadowBlur: 10, shadowColor: 'rgba(238, 102, 102, 0.3)' },
      label: { 
        fontSize: 14, 
        fontWeight: 'bold', 
        color: '#333', 
        position: 'bottom', 
        distance: 8,
        width: 100,
        overflow: 'break'
      },
      children: [
        {
          name: '属性 (Properties)',
          id: 'group_properties',
          itemStyle: { color: '#73c0de' },
          symbolSize: 50,
          label: { fontSize: 14, color: '#333', position: 'bottom' },
          children: properties.map((p, idx) => ({ 
            name: p.label || p.id, 
            id: `prop_${idx}`,
            value: p.type || 'text', 
            itemStyle: { color: '#91cc75' },
            symbolSize: 40
          }))
        },
        {
          name: '目录 (Catalog)',
          id: 'group_catalog',
          itemStyle: { color: '#fac858' },
          symbolSize: 50,
          label: { fontSize: 14, color: '#333', position: 'bottom' },
          children: catalog.map((c, idx) => ({ 
            name: c.label || c.id, 
            id: `cat_${idx}`,
            value: c.required ? '必填' : '选填', 
            itemStyle: { color: '#fc8452' },
            symbolSize: 40
          }))
        }
      ]
    };

    const option = {
      tooltip: {
        trigger: 'item',
        triggerOn: 'mousemove',
        formatter: (params: any) => {
          return params.data.value ? `${params.data.name}: ${params.data.value}` : params.data.name;
        }
      },
      series: [
        {
          type: 'tree',
          data: [eTreeData],
          top: '10%',
          left: '15%',
          bottom: '10%',
          right: '25%',
          symbol: 'circle',
          symbolSize: 20,
          label: {
            position: 'left',
            verticalAlign: 'middle',
            align: 'right',
            fontSize: 14
          },
          leaves: {
            label: {
              position: 'right',
              verticalAlign: 'middle',
              align: 'left'
            }
          },
          expandAndCollapse: false,
          animationDuration: 550,
          animationDurationUpdate: 750
        }
      ]
    };

    chartInstance.current.setOption(option);

    chartInstance.current.on('click', (params) => {
      if (params.data) {
        const data = params.data as any;
        const nodeId = data.id as string;
        if (!nodeId) return;

        if (nodeId === 'root') {
          openFullEditModal();
        } else if (nodeId === 'group_properties' || nodeId === 'group_catalog') {
          // 不可编辑，不做任何事
          return;
        } else if (nodeId.startsWith('prop_')) {
          const idx = parseInt(nodeId.split('_')[1], 10);
          openSmallModal(idx, 'property');
        } else if (nodeId.startsWith('cat_')) {
          const idx = parseInt(nodeId.split('_')[1], 10);
          openSmallModal(idx, 'catalog');
        }
      }
    });

    const handleResize = () => chartInstance.current?.resize();
    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
      chartInstance.current?.dispose();
      chartInstance.current = null;
    };
  }, [selectedTemplate]);

  const openBasicEditModal = () => {
    if (!selectedTemplate) return;
    const payload = selectedTemplate.payload || {};
    basicEditForm.setFieldsValue({
      name: selectedTemplate.name,
      comment: payload.comment || selectedTemplate.name
    });
    setIsBasicEditModalOpen(true);
  };

  const openFullEditModal = () => {
    if (!selectedTemplate) return;
    const payload = selectedTemplate.payload || {};
    const promptConfig = payload.prompt_config || {};
    const schema = (payload.schema as any) || null;
    editForm.setFieldsValue({
      name: selectedTemplate.name,
      comment: payload.comment || selectedTemplate.name,
      properties: payload.properties || [],
      catalog: payload.catalog || [],
      item_key: (payload.item_key as string) || '',
      document_fields: payload.document_fields || [],
      schema_json: schema ? JSON.stringify(schema, null, 2) : '',
      prompt_system: promptConfig.system || '',
      prompt_instruction: promptConfig.instruction || '',
      field_descriptions: promptConfig.field_descriptions || [],
      few_shot_examples: promptConfig.few_shot_examples || [],
    });
    setIsEditModalOpen(true);
  };

  const openSmallModal = (idx: number, type: 'property' | 'catalog') => {
    if (!selectedTemplate) return;
    const payload = selectedTemplate.payload || {};
    setSmallModalData({ type, index: idx });
    if (type === 'property') {
      const item = (payload.properties || [])[idx];
      smallForm.setFieldsValue(item);
    } else {
      const item = (payload.catalog || [])[idx];
      smallForm.setFieldsValue(item);
    }
    setIsSmallModalOpen(true);
  };

  const handleDeleteTemplate = () => {
    if (!selectedTemplate) return;
    Modal.confirm({
      title: '确认删除',
      content: `确定要删除模板 ${selectedTemplate.name} 吗？`,
      onOk: async () => {
        try {
          await deleteKnowledgeTemplate(selectedTemplate.id);
          message.success('删除成功');
          setSelectedTemplate(null);
          fetchTemplates();
        } catch (error) {
          message.error('删除失败');
        }
      }
    });
  };

  const handleBasicEditOk = async () => {
    try {
      const values = await basicEditForm.validateFields();
      const payload = { ...selectedTemplate.payload, comment: values.comment };
      await updateKnowledgeTemplate(selectedTemplate.id, values.name, 'knowledge', payload);
      message.success('基础属性修改成功');
      setIsBasicEditModalOpen(false);
      fetchTemplates();
    } catch (error) {
      message.error('修改失败，请检查表单');
    }
  };

  const handleFullEditOk = async () => {
    try {
      const values = await editForm.validateFields();
      // Build prompt_config from form fields (only include non-empty)
      const promptConfig: Record<string, unknown> = {};
      if (values.prompt_system?.trim()) promptConfig.system = values.prompt_system.trim();
      if (values.prompt_instruction?.trim()) promptConfig.instruction = values.prompt_instruction.trim();
      if (values.field_descriptions?.length) {
        promptConfig.field_descriptions = values.field_descriptions.filter(
          (fd: any) => fd && (fd.id || fd.label)
        );
      }
      if (values.few_shot_examples?.length) {
        promptConfig.few_shot_examples = values.few_shot_examples.filter(
          (ex: any) => ex && (ex.input || ex.output)
        );
      }
      const payload: Record<string, unknown> = {
        comment: values.comment,
        properties: values.properties || [],
        catalog: values.catalog || [],
        content: {}
      };
      // Strict JSON Schema (Schema-First extraction). Empty string keeps
      // auto-compilation from properties/catalog on the backend.
      if (values.schema_json?.trim()) {
        try {
          payload.schema = JSON.parse(values.schema_json);
        } catch {
          message.error('Schema JSON 格式错误，请检查后保存');
          return;
        }
      }
      if (values.document_fields?.length) {
        payload.document_fields = values.document_fields.filter((f: any) => f && (f.id || f.label));
      }
      if (values.item_key?.trim()) {
        payload.item_key = values.item_key.trim();
      }
      if (Object.keys(promptConfig).length > 0) {
        payload.prompt_config = promptConfig;
      }
      await updateKnowledgeTemplate(selectedTemplate.id, values.name, 'knowledge', payload);
      message.success('全局修改成功');
      setIsEditModalOpen(false);
      fetchTemplates();
    } catch (error) {
      message.error('修改失败，请检查表单');
    }
  };

  // Generate a strict JSON Schema from the current properties/catalog fields.
  const generateSchemaFromForm = () => {
    const values = editForm.getFieldsValue();
    const props: any[] = values.properties || [];
    const catalog: any[] = values.catalog || [];
    const schema: any = { type: 'object', properties: {}, required: [], additionalProperties: false };
    const propObj: any = {};
    props.forEach(p => {
      if (p?.id) propObj[p.id] = { type: 'string', title: p.label || p.id, description: p.label || p.id };
    });
    if (Object.keys(propObj).length) {
      schema.properties.properties = { type: 'object', properties: propObj, required: Object.keys(propObj), additionalProperties: false };
      schema.required.push('properties');
    }
    const catObj: any = {};
    catalog.forEach(c => {
      if (c?.id) catObj[c.id] = { type: 'string', title: c.label || c.id, description: c.label || c.id };
    });
    if (Object.keys(catObj).length) {
      schema.properties.content = { type: 'object', properties: catObj, required: Object.keys(catObj), additionalProperties: false };
      schema.required.push('content');
    }
    editForm.setFieldValue('schema_json', JSON.stringify(schema, null, 2));
    message.success('已根据属性/目录生成 Schema，可手动调整后保存');
  };

  const handleSmallEditOk = async () => {
    try {
      const values = await smallForm.validateFields();
      const payload = { ...selectedTemplate.payload };
      if (smallModalData?.type === 'property') {
        payload.properties[smallModalData.index] = { ...payload.properties[smallModalData.index], ...values };
      } else if (smallModalData?.type === 'catalog') {
        payload.catalog[smallModalData.index] = { ...payload.catalog[smallModalData.index], ...values };
      }
      await updateKnowledgeTemplate(selectedTemplate.id, selectedTemplate.name, 'knowledge', payload);
      message.success('修改成功');
      setIsSmallModalOpen(false);
      fetchTemplates();
    } catch (error) {
      message.error('修改失败，请检查表单');
    }
  };

  const handleAddOk = async () => {
    try {
      const values = await addForm.validateFields();
      const payload = {
        comment: values.name,
        properties: [],
        catalog: [],
        content: {}
      };
      await saveKnowledgeTemplate(values.name, 'knowledge', payload);
      message.success('添加成功');
      setIsAddModalOpen(false);
      fetchTemplates();
    } catch (error) {
      message.error('添加失败');
    }
  };

  return (
    <Row gutter={0} style={{ height: 'calc(100vh - 120px)', margin: 0, background: '#f5f5f5', overflow: 'hidden' }}>
      <Col span={5} style={{ background: '#fff', borderRight: '1px solid #e8e8e8', display: 'flex', flexDirection: 'column' }}>
        <div style={{ padding: '16px', borderBottom: '1px solid #f0f0f0', background: '#ffffff' }}>
          <Input 
            value={queryName} 
            onChange={e => setQueryName(e.target.value)} 
            placeholder="搜索知识模板..." 
            prefix={<SearchOutlined style={{ color: '#94a3b8' }} />}
            allowClear
            style={{ borderRadius: 6 }}
          />
        </div>
        <div style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden', padding: '12px 8px' }}>
          {templates.length > 0 ? (
            <AntTree
              className="sidebar-tree"
              blockNode
              treeData={treeData}
              defaultExpandedKeys={['root_category']}
              selectedKeys={selectedTemplate ? [selectedTemplate.id] : []}
              onSelect={(selectedKeys, info: any) => {
                if (info.node.template) {
                  setSelectedTemplate(info.node.template);
                }
              }}
              style={{ fontSize: 14 }}
            />
          ) : (
            <div style={{ padding: 16, color: '#999', textAlign: 'center' }}>暂无模板</div>
          )}
        </div>
        <div style={{ padding: '12px', borderTop: '1px solid #f0f0f0', display: 'flex', justifyContent: 'center', background: '#ffffff' }}>
          <Space>
            <Button type="primary" size="small" icon={<PlusOutlined />} onClick={() => { addForm.resetFields(); setIsAddModalOpen(true); }}>新增</Button>
            <Button size="small" icon={<EditOutlined />} onClick={openBasicEditModal} disabled={!selectedTemplate}>修改</Button>
            <Button danger size="small" type="text" icon={<DeleteOutlined />} onClick={handleDeleteTemplate} disabled={!selectedTemplate}>删除</Button>
          </Space>
        </div>
      </Col>
      <Col span={19} style={{ height: '100%', display: 'flex', flexDirection: 'column', padding: '16px' }}>
        <div style={{ background: '#fff', flex: 1, borderRadius: '8px', boxShadow: '0 2px 8px rgba(0,0,0,0.05)', position: 'relative' }}>
          {!selectedTemplate ? (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#999' }}>
              请在左侧选择知识模板
            </div>
          ) : (
            <>
              <div style={{ position: 'absolute', top: 16, left: 16, zIndex: 10 }}>
                <Typography.Text type="secondary">
                  💡 提示：点击中心节点编辑全局属性，点击外围属性/目录进行单项修改
                </Typography.Text>
              </div>
              <div ref={chartRef} style={{ width: '100%', height: '100%' }}></div>
            </>
          )}
        </div>
      </Col>

      {/* Add Modal */}
      <Modal title="新增知识结构模板" open={isAddModalOpen} onOk={handleAddOk} onCancel={() => setIsAddModalOpen(false)}>
        <Form form={addForm} layout="vertical">
          <Form.Item name="name" label="模板名称" rules={[{ required: true, message: '请输入模板名称' }]}>
            <Input placeholder="例如：疾病知识" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Basic Edit Modal (Left Sidebar Edit) */}
      <Modal title="修改模板基本信息" open={isBasicEditModalOpen} onOk={handleBasicEditOk} onCancel={() => setIsBasicEditModalOpen(false)}>
        <Form form={basicEditForm} layout="vertical">
          <Form.Item name="name" label="模板名称" rules={[{ required: true, message: '请输入模板名称' }]}>
            <Input placeholder="输入模板名称" />
          </Form.Item>
          <Form.Item name="comment" label="模板备注">
            <Input placeholder="模板备注信息" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Small Edit Modal (Single Item) */}
      <Modal 
        title={smallModalData?.type === 'property' ? "修改单项：知识属性" : "修改单项：知识目录"} 
        open={isSmallModalOpen} 
        onOk={handleSmallEditOk} 
        onCancel={() => setIsSmallModalOpen(false)}
        destroyOnClose
      >
        <Form form={smallForm} layout="vertical">
          <Form.Item name="id" label="字段编号 (id)" rules={[{ required: true }]}>
            <Input placeholder="例如: engName" />
          </Form.Item>
          <Form.Item name="label" label="名称 (label)" rules={[{ required: true }]}>
            <Input placeholder="例如: 英文名" />
          </Form.Item>
          {smallModalData?.type === 'property' && (
            <>
              <Form.Item name="type" label="类型 (type)" initialValue="text">
                <Select>
                  <Select.Option value="text">普通文本</Select.Option>
                  <Select.Option value="select">下拉单选</Select.Option>
                </Select>
              </Form.Item>
              <Form.Item name="dictName" label="字典名 (dictName)">
                <Input placeholder="例如: YES_NOT_DICT" />
              </Form.Item>
            </>
          )}
          {smallModalData?.type === 'catalog' && (
            <Form.Item name="required" valuePropName="checked">
              <Checkbox>必填项</Checkbox>
            </Form.Item>
          )}
        </Form>
      </Modal>

      {/* Full Edit Modal */}
      <Modal 
        title={<Typography.Title level={4} style={{ margin: 0 }}>编辑知识结构模板</Typography.Title>} 
        open={isEditModalOpen} 
        onOk={handleFullEditOk} 
        onCancel={() => setIsEditModalOpen(false)} 
        width={1000}
        styles={{ body: { maxHeight: '70vh', overflowY: 'auto', padding: '16px 24px' } }}
        destroyOnClose
      >
        <Form form={editForm} layout="vertical">
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item name="name" label="模板名称" rules={[{ required: true }]}>
                <Input placeholder="输入模板名称" />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="comment" label="模板备注">
                <Input placeholder="模板备注信息" />
              </Form.Item>
            </Col>
          </Row>

          <Collapse defaultActiveKey={['1', '2']} ghost style={{ marginTop: 16 }}>
            {/* Properties Panel */}
            <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#1677ff' }}>知识属性 (Properties)</Typography.Text>} key="1" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginBottom: 16, background: '#fafafa' }}>
              <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                <Col span={6}>字段编号 (id)</Col>
                <Col span={6}>名称 (label)</Col>
                <Col span={5}>类型 (type)</Col>
                <Col span={6}>字典名 (dictName)</Col>
                <Col span={1}></Col>
              </Row>
              <Form.List name="properties">
                {(fields, { add, remove }) => (
                  <>
                    {fields.map(({ key, name, ...restField }) => (
                      <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                        <Col span={6}>
                          <Form.Item {...restField} name={[name, 'id']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="例如: engName" />
                          </Form.Item>
                        </Col>
                        <Col span={6}>
                          <Form.Item {...restField} name={[name, 'label']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="例如: 英文名" />
                          </Form.Item>
                        </Col>
                        <Col span={5}>
                          <Form.Item {...restField} name={[name, 'type']} initialValue="text" style={{ marginBottom: 0 }}>
                            <Select style={{ width: '100%' }}>
                              <Select.Option value="text">普通文本</Select.Option>
                              <Select.Option value="select">下拉单选</Select.Option>
                            </Select>
                          </Form.Item>
                        </Col>
                        <Col span={6}>
                          <Form.Item {...restField} name={[name, 'dictName']} style={{ marginBottom: 0 }}>
                            <Input placeholder="例如: YES_NOT_DICT" />
                          </Form.Item>
                        </Col>
                        <Col span={1} style={{ textAlign: 'center' }}>
                          <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                        </Col>
                      </Row>
                    ))}
                    <Button type="dashed" onClick={() => add({ type: 'text' })} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                      添加属性
                    </Button>
                  </>
                )}
              </Form.List>
            </Collapse.Panel>

            {/* Catalog Panel */}
            <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#52c41a' }}>知识目录 (Catalog)</Typography.Text>} key="2" style={{ border: '1px solid #e8e8e8', borderRadius: 8, background: '#fafafa' }}>
              <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                <Col span={8}>字段编号 (id)</Col>
                <Col span={8}>名称 (label)</Col>
                <Col span={6} style={{ textAlign: 'center' }}>是否必填 (required)</Col>
                <Col span={2}></Col>
              </Row>
              <Form.List name="catalog">
                {(fields, { add, remove }) => (
                  <>
                    {fields.map(({ key, name, ...restField }) => (
                      <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                        <Col span={8}>
                          <Form.Item {...restField} name={[name, 'id']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="例如: summary" />
                          </Form.Item>
                        </Col>
                        <Col span={8}>
                          <Form.Item {...restField} name={[name, 'label']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="例如: 概述" />
                          </Form.Item>
                        </Col>
                        <Col span={6}>
                          <Form.Item {...restField} name={[name, 'required']} valuePropName="checked" style={{ marginBottom: 0, textAlign: 'center' }}>
                            <Checkbox>必填项</Checkbox>
                          </Form.Item>
                        </Col>
                        <Col span={2} style={{ textAlign: 'center' }}>
                          <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                        </Col>
                      </Row>
                    ))}
                    <Button type="dashed" onClick={() => add({ required: false })} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                      添加目录
                    </Button>
                  </>
                )}
              </Form.List>
            </Collapse.Panel>

            {/* Prompt Config Panel */}
            <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#722ed1' }}>提示词配置 (Prompt)</Typography.Text>} key="3" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginTop: 16, background: '#fafafa' }}>
              <Typography.Paragraph type="secondary" style={{ marginBottom: 16 }}>
                配置后优先使用模板级提示词，留空则使用全局默认提示词。
              </Typography.Paragraph>
              <Form.Item name="prompt_system" label="系统指令 (System Prompt)" tooltip="定义 LLM 的角色和通用规则，留空使用全局默认">
                <Input.TextArea rows={3} placeholder="留空使用全局默认。例如：你是一个精确的中文医学知识提取助手..." />
              </Form.Item>
              <Form.Item name="prompt_instruction" label="抽取指令 (Instruction)" tooltip="定义输出格式和抽取要求，留空使用全局默认">
                <Input.TextArea rows={3} placeholder="留空使用全局默认。例如：从下方文档中提取结构化知识..." />
              </Form.Item>

              <Divider plain>字段描述与约束</Divider>
              <Form.List name="field_descriptions">
                {(fields, { add, remove }) => (
                  <>
                    {fields.map(({ key, name, ...restField }) => (
                      <Row key={key} gutter={8} style={{ marginBottom: 8 }} align="top">
                        <Col span={4}>
                          <Form.Item {...restField} name={[name, 'id']} style={{ marginBottom: 0 }}>
                            <Input placeholder="字段ID" />
                          </Form.Item>
                        </Col>
                        <Col span={4}>
                          <Form.Item {...restField} name={[name, 'label']} style={{ marginBottom: 0 }}>
                            <Input placeholder="字段名" />
                          </Form.Item>
                        </Col>
                        <Col span={7}>
                          <Form.Item {...restField} name={[name, 'description']} style={{ marginBottom: 0 }}>
                            <Input placeholder="描述：提取什么内容" />
                          </Form.Item>
                        </Col>
                        <Col span={5}>
                          <Form.Item {...restField} name={[name, 'constraint']} style={{ marginBottom: 0 }}>
                            <Input placeholder="约束：如≤ 20字" />
                          </Form.Item>
                        </Col>
                        <Col span={3}>
                          <Form.Item {...restField} name={[name, 'example_value']} style={{ marginBottom: 0 }}>
                            <Input placeholder="示例值" />
                          </Form.Item>
                        </Col>
                        <Col span={1} style={{ textAlign: 'center', paddingTop: 8 }}>
                          <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer' }} />
                        </Col>
                      </Row>
                    ))}
                    <Button type="dashed" onClick={() => add()} block icon={<PlusOutlined />} size="small">
                      添加字段描述
                    </Button>
                  </>
                )}
              </Form.List>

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
                          <Input.TextArea rows={2} placeholder='示例输出，如 {"properties": {...}, "content": {...}}' />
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

            {/* Strict Schema Panel (Schema-First extraction) */}
            <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#fa8c16' }}>抽取约束 (Strict Schema)</Typography.Text>} key="4" style={{ border: '1px solid #e8e8e8', borderRadius: 8, marginTop: 16, background: '#fafafa' }}>
              <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
                通过 JSON Schema 约束 LLM 输出结构（严格模式）。留空时系统会从「知识属性/目录」自动编译；
                填入后以此为准。支持 maxLength / enum / description 等约束提升抽取准确性。
              </Typography.Paragraph>
              <Space style={{ marginBottom: 12 }}>
                <Button size="small" icon={<PlusOutlined />} onClick={generateSchemaFromForm}>
                  从属性/目录自动生成
                </Button>
              </Space>
              <Form.Item name="schema_json" style={{ marginBottom: 12 }}>
                <Input.TextArea
                  rows={8}
                  placeholder={'留空自动编译；或粘贴 JSON Schema，例如：\n{"type":"object","properties":{"properties":{"type":"object","properties":{"genericName":{"type":"string","maxLength":50}}}}}'}
                  style={{ fontFamily: 'monospace', fontSize: 12 }}
                />
              </Form.Item>

              <Divider plain>条目主键 (Item Key)</Divider>
              <Typography.Paragraph type="secondary" style={{ marginBottom: 8, fontSize: 12 }}>
                填写属性字段 id（如 examName / genericName）。配置后文档将按该字段的每个实体值产出独立知识条目（如每种检验/药品各一条）；留空则整篇文档产出单条。
              </Typography.Paragraph>
              <Form.Item name="item_key" style={{ marginBottom: 16 }}>
                <Input placeholder="例如: examName（检验模板）/ genericName（药品模板）" />
              </Form.Item>

              <Divider plain>文档级字段 (Document Fields)</Divider>
              <Typography.Paragraph type="secondary" style={{ marginBottom: 8, fontSize: 12 }}>
                从整篇文档提取一次（标题/版本/发布机构等），与章节级字段相互独立。
              </Typography.Paragraph>
              <Form.List name="document_fields">
                {(fields, { add, remove }) => (
                  <>
                    {fields.map(({ key, name, ...restField }) => (
                      <Row key={key} gutter={8} style={{ marginBottom: 8 }} align="middle">
                        <Col span={8}>
                          <Form.Item {...restField} name={[name, 'id']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="字段ID，如: version" />
                          </Form.Item>
                        </Col>
                        <Col span={8}>
                          <Form.Item {...restField} name={[name, 'label']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                            <Input placeholder="名称，如: 版本号" />
                          </Form.Item>
                        </Col>
                        <Col span={6}>
                          <Form.Item {...restField} name={[name, 'description']} style={{ marginBottom: 0 }}>
                            <Input placeholder="描述（可选）" />
                          </Form.Item>
                        </Col>
                        <Col span={2} style={{ textAlign: 'center' }}>
                          <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                        </Col>
                      </Row>
                    ))}
                    <Button type="dashed" onClick={() => add()} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                      添加文档级字段
                    </Button>
                  </>
                )}
              </Form.List>
            </Collapse.Panel>
          </Collapse>
        </Form>
      </Modal>
    </Row>
  );
}

