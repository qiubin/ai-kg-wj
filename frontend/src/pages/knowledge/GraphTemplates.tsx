import { PlusOutlined, EditOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Col, Input, Row, Space, Typography, message, Modal, Form, Select, InputNumber, Tree, Collapse, Divider } from 'antd';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { listKnowledgeTemplates, saveKnowledgeTemplate, updateKnowledgeTemplate, deleteKnowledgeTemplate } from '../../api/knowledge';
import { getPromptConfigs } from '../../api/prompts';

interface PropertyItem {
  name: string;
  code: string;
  order: number;
  field_type: string;
  display: string;
  targetClassCode?: string;
}

// 当前后端/抽取使用新格式 node_classes / relation_templates；
// 页面内部仍沿用旧版单节点编辑模型（code/name/properties/relations），
// 这里做双向映射，旧格式（node_label/node_name/properties[field_type]）也兼容读取。
interface PageModel {
  code: string;
  name: string;
  properties: PropertyItem[];
  relations: PropertyItem[];
}

function stripModelSuffix(name: string): string {
  return (name || '').replace(/\s*图谱模型\s*$/, '').trim() || name || '';
}

function toPageModel(payload: any): PageModel {
  const nc = Array.isArray(payload?.node_classes) ? payload.node_classes[0] : null;
  if (nc) {
    const properties: PropertyItem[] = (nc.properties || []).map((p: any) => ({
      name: p.label || p.name || p.id || '',
      code: p.id || p.code || '',
      order: p.order,
      field_type: p.type || 'string',
      display: p.display || '展示',
    }));
    const relations: PropertyItem[] = (payload.relation_templates || []).map((r: any) => ({
      name: r.relationName || r.relation_name || r.relationCode || r.relation_code || '',
      code: r.relationCode || r.relation_code || '',
      order: r.order,
      field_type: 'relation',
      display: '展示',
      targetClassCode: r.targetClassCode || r.target_class_code || '',
    }));
    return {
      code: nc.classCode || nc.class_code || '',
      name: nc.className || nc.class_name || '',
      properties,
      relations,
    };
  }
  // 旧格式兼容
  const legacy: PropertyItem[] = (payload?.properties || []).map((p: any) => ({ ...p }));
  return {
    code: payload?.node_label || '',
    name: payload?.node_name || '',
    properties: legacy.filter(p => p.field_type !== 'relation'),
    relations: legacy.filter(p => p.field_type === 'relation'),
  };
}

function toPayload(payload: any, model: PageModel): any {
  // 防"整体覆盖式保存"清空模板：model 为空快照（页面状态未就绪/编辑弹窗
  // 未带出内容）时，保留原 payload 的属性与关系，只允许改 code/name。
  // 曾两次把疾病模板的 7 属性/14 关系存成空——保存必须是有意的编辑，
  // 而不是"顺手抹掉没加载出来的内容"。
  const nc = Array.isArray(payload?.node_classes) ? payload.node_classes[0] : null;
  const next: any = { ...payload };
  const modelProps = model.properties?.length ? model.properties
    : (nc?.properties || []).map((p: any) => ({
        name: p.label || p.name || p.id || '',
        code: p.id || p.code || '',
        order: p.order,
        field_type: p.type || 'string',
        display: p.display || '展示',
      }));
  const modelRels = model.relations?.length ? model.relations
    : (payload?.relation_templates || []).map((r: any) => ({
        name: r.relationName || r.relationName || r.relationCode || '',
        code: r.relationCode || r.relation_code || '',
        order: r.order,
        field_type: 'relation',
        display: '展示',
        targetClassCode: r.targetClassCode || r.target_class_code || '',
      }));
  next.node_classes = [
    {
      ...(nc || {}),
      classCode: model.code,
      className: model.name,
      properties: modelProps.map((p: PropertyItem) => {
        const old = (nc?.properties || []).find((x: any) => (x.id || x.code) === p.code);
        return {
          ...(old || {}),
          id: p.code,
          label: p.name,
          order: p.order,
          type: p.field_type || 'string',
          display: p.display || '展示',
        };
      }),
    },
  ];
  next.relation_templates = modelRels.map((r: PropertyItem) => {
    const old = (payload?.relation_templates || []).find((x: any) => (x.relationCode || x.relation_code) === r.code);
    return {
      ...(old || {}),
      relationCode: r.code,
      relationName: r.name,
      sourceClassCode: model.code || (old?.sourceClassCode || old?.source_class_code || ''),
      targetClassCode: r.targetClassCode || (old?.targetClassCode || old?.target_class_code || ''),
      order: r.order,
    };
  });
  delete next.node_label;
  delete next.node_name;
  delete next.properties;
  return next;
}

export function GraphTemplates() {
  const [templates, setTemplates] = useState<any[]>([]);
  const [selectedTemplate, setSelectedTemplate] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  
  // Basic Info Modal (for left sidebar Add / Edit)
  const [isBasicModalOpen, setIsBasicModalOpen] = useState(false);
  const [basicMode, setBasicMode] = useState<'add' | 'edit'>('add');
  const [basicForm] = Form.useForm();

  // Full Node / Property / Relation Modal (for right side chart clicks)
  const [isItemModalOpen, setIsItemModalOpen] = useState(false);
  const [itemForm] = Form.useForm();
  const [editingItem, setEditingItem] = useState<{ type: 'full_node' | 'property' | 'relation', index?: number } | null>(null);
  
  const chartRef = useRef<HTMLDivElement>(null);
  const chartInstance = useRef<echarts.ECharts | null>(null);
  // 代码内置的默认提示词：用于预填输入框与「恢复默认」——空文本框+截断示例
  // 是"不知道怎么配置"的根因。
  const [promptDefaults, setPromptDefaults] = useState<Record<string, string>>({});

  const pageModel = useMemo<PageModel | null>(() => {
    if (!selectedTemplate) return null;
    return toPageModel(selectedTemplate.payload || {});
  }, [selectedTemplate]);

  async function fetchTemplates(selectId?: string) {
    setLoading(true);
    try {
      const data = await listKnowledgeTemplates('graph');
      setTemplates(data);
      if (data.length > 0) {
        const targetId = selectId || selectedTemplate?.id;
        const target = targetId ? data.find(t => t.id === targetId) : data[0];
        setSelectedTemplate(target || data[0]);
      } else {
        setSelectedTemplate(null);
      }
    } catch (error) {
      message.error('加载图谱模板失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    fetchTemplates();
    getPromptConfigs()
      .then((res) => setPromptDefaults(res.defaults || {}))
      .catch(() => { /* 默认值拿不到时退化为空框（与旧行为一致） */ });
  }, []);

  // --- Basic Actions (Left Sidebar) ---
  const openBasicAdd = () => {
    setBasicMode('add');
    basicForm.resetFields();
    setIsBasicModalOpen(true);
  };

  const openBasicEdit = () => {
    if (!selectedTemplate) return;
    setBasicMode('edit');
    basicForm.setFieldsValue({
      name: selectedTemplate.name,
      code: pageModel?.code || ''
    });
    setIsBasicModalOpen(true);
  };

  const handleBasicOk = async () => {
    try {
      const values = await basicForm.validateFields();
      if (basicMode === 'add') {
        const payload = {
          node_classes: [{
            classCode: values.code,
            className: stripModelSuffix(values.name),
            properties: [],
          }],
          relation_templates: [],
        };
        const created = await saveKnowledgeTemplate(values.name, 'graph', payload);
        message.success('新增成功');
        setIsBasicModalOpen(false);
        fetchTemplates(created.id);
      } else {
        const model = pageModel || { code: '', name: '', properties: [], relations: [] };
        const payload = toPayload(selectedTemplate.payload || {}, {
          ...model,
          code: values.code,
          name: stripModelSuffix(values.name),
        });
        await updateKnowledgeTemplate(selectedTemplate.id, values.name, 'graph', payload);
        message.success('基本信息修改成功');
        setIsBasicModalOpen(false);
        fetchTemplates(selectedTemplate.id);
      }
    } catch {
      message.error('保存失败，请检查表单');
    }
  };

  // --- Full Node Actions (Right Side Chart) ---
  const openFullNodeEditor = () => {
    if (!selectedTemplate) return;
    const payload = selectedTemplate.payload || {};
    const model = pageModel || { code: '', name: '', properties: [], relations: [] };
    const promptConfig = payload.prompt_config || {};
    setEditingItem({ type: 'full_node' });
    // 预填"当前生效"的提示词（模板覆盖值，否则全局默认），让用户看着默认值改
    itemForm.setFieldsValue({
      name: selectedTemplate.name,
      code: model.code,
      node_properties: model.properties,
      node_relations: model.relations,
      prompt_system: promptConfig.system ?? promptDefaults.graph_system ?? '',
      prompt_instruction: promptConfig.instruction ?? promptDefaults.graph_instruction ?? '',
      few_shot_examples: promptConfig.few_shot_examples || [],
    });
    setIsItemModalOpen(true);
  };

  const openPropOrRelEditor = (idx: number, propType: 'property' | 'relation') => {
    if (!selectedTemplate) return;
    const model = pageModel || { code: '', name: '', properties: [], relations: [] };
    const list = propType === 'relation' ? model.relations : model.properties;
    const prop = list[idx];
    setEditingItem({ type: propType, index: idx });
    itemForm.setFieldsValue(prop);
    setIsItemModalOpen(true);
  };

  const handleDeleteTemplate = () => {
    if (!selectedTemplate) return;
    Modal.confirm({
      title: '确认删除',
      content: `确定要删除模板 "${selectedTemplate.name}" 吗？`,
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

  const handleItemOk = async () => {
    try {
      const values = await itemForm.validateFields();
      const currentPayload = selectedTemplate.payload || {};
      const model = toPageModel(currentPayload);
      let payloadToSave: any = currentPayload;

      let templateNameToSave = selectedTemplate.name;

      if (editingItem?.type === 'full_node') {
        templateNameToSave = values.name;
        const existingProps = model.properties;
        const existingRels = model.relations;
        model.code = values.code;
        model.name = stripModelSuffix(values.name);
        model.properties = (values.node_properties || []).map((p: any) => {
          const old = existingProps.find(x => x.code === p.code);
          return { ...(old || {}), ...p, field_type: p.field_type || 'string', display: p.display || '展示' };
        });
        model.relations = (values.node_relations || []).map((r: any) => {
          const old = existingRels.find(x => x.code === r.code);
          return { ...(old || {}), ...r, field_type: 'relation', display: r.display || '展示' };
        });
        payloadToSave = toPayload(currentPayload, model);
        // Build prompt_config：与默认值相同即视为"未覆盖"（这样默认提示词日后
        // 升级仍能生效），只有真正改过的内容才落到模板上。
        const promptConfig: Record<string, unknown> = {};
        const systemVal = String(values.prompt_system ?? '').trim();
        const instructionVal = String(values.prompt_instruction ?? '').trim();
        if (systemVal && systemVal !== (promptDefaults.graph_system ?? '').trim()) {
          promptConfig.system = systemVal;
        }
        if (instructionVal && instructionVal !== (promptDefaults.graph_instruction ?? '').trim()) {
          promptConfig.instruction = instructionVal;
        }
        if (values.few_shot_examples?.length) {
          promptConfig.few_shot_examples = values.few_shot_examples.filter(
            (ex: any) => ex && (ex.input || ex.output)
          );
        }
        if (Object.keys(promptConfig).length > 0) {
          payloadToSave.prompt_config = promptConfig;
        } else {
          delete payloadToSave.prompt_config;
        }
      } else if ((editingItem?.type === 'property' || editingItem?.type === 'relation') && editingItem.index !== undefined) {
        if (editingItem.type === 'relation') {
          const old = model.relations[editingItem.index] || {};
          model.relations[editingItem.index] = { ...old, ...values, field_type: 'relation' };
        } else {
          const old = model.properties[editingItem.index] || {};
          model.properties[editingItem.index] = { ...old, ...values };
        }
        payloadToSave = toPayload(currentPayload, model);
      }

      await updateKnowledgeTemplate(selectedTemplate.id, templateNameToSave, 'graph', payloadToSave);
      message.success('保存成功');
      setIsItemModalOpen(false);
      fetchTemplates(selectedTemplate.id);
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: unknown } } } | null)
        ?.response?.data?.detail;
      message.error(typeof detail === 'string' && detail ? `保存失败：${detail}` : '保存失败，请检查表单');
    }
  };

  // ECharts render logic
  useEffect(() => {
    if (!chartRef.current || !selectedTemplate) return;

    if (chartInstance.current) {
      chartInstance.current.dispose();
    }
    
    chartInstance.current = echarts.init(chartRef.current);
    
    const model = pageModel || { code: '', name: '', properties: [], relations: [] };
    const spokes = [
      ...model.properties.map((p, i) => ({ ...p, __kind: 'property', __index: i })),
      ...model.relations.map((r, i) => ({ ...r, __kind: 'relation', __index: i })),
    ];
    const rootName = selectedTemplate.name || '未命名节点';

    const eNodes: any[] = [
      {
        id: 'root',
        name: rootName.replace(' 图谱模型', '').replace('图谱模型', ''), // 显示短名字
        symbol: 'circle',
        symbolSize: 100,
        itemStyle: { color: '#ee6666', borderColor: '#ea5455', borderWidth: 2, shadowBlur: 10, shadowColor: 'rgba(238, 102, 102, 0.3)' },
        label: { fontSize: 16, fontWeight: 'bold', color: '#fff' }
      }
    ];

    const eLinks: any[] = [];

    spokes.forEach((p, idx) => {
      const isRelation = p.__kind === 'relation';
      
      // 关系：菱形 (diamond), 柔和黄绿色 或 柔和紫色
      // 属性：圆角矩形 (roundRect), 柔和蓝色
      const color = isRelation ? '#fac858' : '#73c0de'; 
      const borderColor = isRelation ? '#f8b422' : '#5ab1ef';
      const fontColor = isRelation ? '#333' : '#fff';
      const symbol = isRelation ? 'diamond' : 'roundRect';
      const symbolSize = isRelation ? 70 : [90, 36];
      
      eNodes.push({
        id: `prop_${idx}`,
        name: p.name,
        symbol: symbol,
        symbolSize: symbolSize,
        itemStyle: { color: color, borderColor: borderColor, borderWidth: 1, shadowBlur: 6, shadowColor: 'rgba(0,0,0,0.1)', borderRadius: 4 },
        label: { fontSize: 13, fontWeight: 'normal', width: 80, overflow: 'truncate', color: fontColor }
      });

      eLinks.push({
        source: 'root',
        target: `prop_${idx}`,
        lineStyle: { 
          color: isRelation ? '#fac858' : '#a0c5e8',
          width: isRelation ? 2 : 1.5,
          type: isRelation ? 'dashed' : 'solid'
        }
      });
    });

    const option = {
      tooltip: {
        formatter: '{b}'
      },
      animationDurationUpdate: 1500,
      animationEasingUpdate: 'quinticInOut' as const,
      series: [
        {
          type: 'graph',
          layout: 'force',
          data: eNodes,
          links: eLinks,
          roam: true,
          label: {
            show: true,
            position: 'inside',
            formatter: '{b}',
            color: '#fff'
          },
          force: {
            repulsion: 1500,
            edgeLength: [120, 250],
            layoutAnimation: false
          }
        }
      ]
    };

    chartInstance.current.setOption(option);
    
    chartInstance.current.on('click', (params) => {
      if (params.dataType === 'node' && params.data) {
        const data = params.data as any;
        const nodeId = data.id as string;
        if (nodeId === 'root') {
          openFullNodeEditor();
        } else if (nodeId.startsWith('prop_')) {
          const idx = parseInt(nodeId.split('_')[1], 10);
          const item = spokes[idx];
          if (item) openPropOrRelEditor(item.__index, item.__kind as 'property' | 'relation');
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
  }, [selectedTemplate, pageModel]);

  // 构建 Tree 数据
  const [queryName, setQueryName] = useState('');
  const filteredTemplates = templates.filter(t => !queryName || t.name.includes(queryName));

  const treeData = [
    {
      title: <span style={{ fontWeight: 600, color: '#0F172A' }}>图谱节点标签</span>,
      key: 'root_category',
      selectable: false, // Parent category should not be selectable
      children: filteredTemplates.map(t => ({
        title: t.name.replace(' 图谱模型', '').replace('图谱模型', ''), // 缩短显示名称
        key: t.id,
        isLeaf: true
      }))
    }
  ];

  return (
    <Row gutter={0} style={{ height: 'calc(100vh - 120px)', margin: 0, background: '#f5f5f5', overflow: 'hidden' }}>
      <Col span={5} style={{ height: '100%', background: '#fff', borderRight: '1px solid #e8e8e8', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <div style={{ padding: '16px', borderBottom: '1px solid #f0f0f0', background: '#ffffff' }}>
          <Input 
            prefix={<PlusOutlined style={{ display: 'none' }} />} // Just a placeholder trick to use prefix later if needed
            value={queryName} 
            onChange={e => setQueryName(e.target.value)} 
            placeholder="搜索图谱模板..." 
            allowClear
            style={{ borderRadius: 6 }}
          />
        </div>
        <div style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden', padding: '12px 8px' }}>
          {templates.length > 0 ? (
            <Tree
              className="sidebar-tree"
              blockNode
              treeData={treeData}
              defaultExpandedKeys={['root_category']}
              selectedKeys={selectedTemplate ? [selectedTemplate.id] : []}
              onSelect={(selectedKeys) => {
                if (selectedKeys.length > 0) {
                  const t = templates.find(x => x.id === selectedKeys[0]);
                    if (t) setSelectedTemplate(t);
                  }
                }}
                style={{ fontSize: 14 }}
              />
            ) : (
              <div style={{ textAlign: 'center', color: '#999', marginTop: 50 }}>加载中...</div>
            )}
          </div>
        <div style={{ padding: '12px', borderTop: '1px solid #f0f0f0', display: 'flex', justifyContent: 'center', background: '#ffffff' }}>
          <Space>
            <Button type="primary" size="small" icon={<PlusOutlined />} onClick={openBasicAdd}>新增</Button>
            <Button size="small" icon={<EditOutlined />} onClick={openBasicEdit} disabled={!selectedTemplate}>修改</Button>
            <Button danger size="small" type="text" icon={<DeleteOutlined />} onClick={handleDeleteTemplate} disabled={!selectedTemplate}>删除</Button>
          </Space>
        </div>
      </Col>
      
      <Col span={19} style={{ height: '100%', display: 'flex', flexDirection: 'column', padding: '16px' }}>
        <div style={{ background: '#fff', flex: 1, borderRadius: '8px', boxShadow: '0 2px 8px rgba(0,0,0,0.05)', position: 'relative' }}>
          {!selectedTemplate ? (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#999' }}>
              请在左侧选择图谱模板
            </div>
          ) : (
            <>
              <div style={{ position: 'absolute', top: 16, left: 16, zIndex: 10 }}>
                 <Typography.Text type="secondary">💡 提示：点击中心大节点编辑全部，点击单个周围节点仅修改单项</Typography.Text>
              </div>
              <div ref={chartRef} style={{ width: '100%', height: '100%' }}></div>
            </>
          )}
        </div>
      </Col>

      {/* Basic Edit Modal (Left Sidebar Add/Edit) */}
      <Modal 
        title={basicMode === 'add' ? "新增实体模型基本信息" : "修改实体模型基本信息"} 
        open={isBasicModalOpen} 
        onOk={handleBasicOk} 
        onCancel={() => setIsBasicModalOpen(false)}
        destroyOnClose
      >
        <Form form={basicForm} layout="vertical">
          <Form.Item name="name" label="实体名称 (如: 疾病 图谱模型)" rules={[{ required: true }]}>
            <Input placeholder="输入中文名称" />
          </Form.Item>
          <Form.Item name="code" label="实体编号 (如: Disease)" rules={[{ required: true }]}>
            <Input placeholder="输入英文编号" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Full Item Modal */}
      <Modal 
        title={
          editingItem?.type === 'full_node' ? '编辑图谱节点标签 (查看全部)' :
          editingItem?.type === 'relation' ? '编辑关系字段' : '编辑属性字段'
        } 
        open={isItemModalOpen} 
        onOk={handleItemOk} 
        onCancel={() => setIsItemModalOpen(false)} 
        width={editingItem?.type === 'full_node' ? 900 : 500}
        destroyOnClose
        okText="保存"
      >
        <Form form={itemForm} layout="vertical">
          { editingItem?.type === 'full_node' && (
            <>
              <Row gutter={16}>
                <Col span={12}>
                  <Form.Item name="name" label="实体名称 (如: 疾病 图谱模型)" rules={[{ required: true }]}>
                    <Input placeholder="输入中文名称" />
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
                    <Col span={3}>排序</Col>
                    <Col span={5}>类型</Col>
                    <Col span={4}>展示状态</Col>
                    <Col span={1}></Col>
                  </Row>
                  <Form.List name="node_properties">
                    {(fields, { add, remove }) => (
                      <>
                        {fields.map(({ key, name, ...restField }) => (
                          <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                            <Col span={5}>
                              <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="属性名称" />
                              </Form.Item>
                            </Col>
                            <Col span={6}>
                              <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="英文字段名" />
                              </Form.Item>
                            </Col>
                            <Col span={3}>
                              <Form.Item {...restField} name={[name, 'order']} style={{ marginBottom: 0 }}>
                                <InputNumber placeholder="排序" min={1} style={{ width: '100%' }} />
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
                            <Col span={4}>
                              <Form.Item {...restField} name={[name, 'display']} initialValue="展示" style={{ marginBottom: 0 }}>
                                <Select style={{ width: '100%' }}>
                                  <Select.Option value="展示">展示</Select.Option>
                                  <Select.Option value="不展示">隐藏</Select.Option>
                                </Select>
                              </Form.Item>
                            </Col>
                            <Col span={1} style={{ textAlign: 'center' }}>
                              <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                            </Col>
                          </Row>
                        ))}
                        <Button type="dashed" onClick={() => add({ field_type: 'string', display: '展示' })} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                          添加节点属性
                        </Button>
                      </>
                    )}
                  </Form.List>
                </Collapse.Panel>

                <Collapse.Panel header={<Typography.Text strong style={{ fontSize: 16, color: '#52c41a' }}>节点关系</Typography.Text>} key="2" style={{ border: '1px solid #e8e8e8', borderRadius: 8, background: '#fafafa' }}>
                  <Row gutter={8} style={{ paddingBottom: 8, marginBottom: 8, borderBottom: '1px solid #f0f0f0', fontWeight: 500, color: '#666' }}>
                    <Col span={5}>名称</Col>
                    <Col span={6}>字段编号 (Code)</Col>
                    <Col span={3}>排序</Col>
                    <Col span={5}>类型</Col>
                    <Col span={4}>展示状态</Col>
                    <Col span={1}></Col>
                  </Row>
                  <Form.List name="node_relations">
                    {(fields, { add, remove }) => (
                      <>
                        {fields.map(({ key, name, ...restField }) => (
                          <Row key={key} gutter={8} style={{ marginBottom: 12 }} align="middle">
                            <Col span={5}>
                              <Form.Item {...restField} name={[name, 'name']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="关系名称" />
                              </Form.Item>
                            </Col>
                            <Col span={6}>
                              <Form.Item {...restField} name={[name, 'code']} rules={[{ required: true, message: '必填' }]} style={{ marginBottom: 0 }}>
                                <Input placeholder="英文关系名" />
                              </Form.Item>
                            </Col>
                            <Col span={3}>
                              <Form.Item {...restField} name={[name, 'order']} style={{ marginBottom: 0 }}>
                                <InputNumber placeholder="排序" min={1} style={{ width: '100%' }} />
                              </Form.Item>
                            </Col>
                            <Col span={5}>
                              <Form.Item {...restField} name={[name, 'field_type']} initialValue="relation" style={{ marginBottom: 0 }}>
                                <Select style={{ width: '100%' }}>
                                  <Select.Option value="relation">关联图谱节点</Select.Option>
                                </Select>
                              </Form.Item>
                            </Col>
                            <Col span={4}>
                              <Form.Item {...restField} name={[name, 'display']} initialValue="展示" style={{ marginBottom: 0 }}>
                                <Select style={{ width: '100%' }}>
                                  <Select.Option value="展示">展示</Select.Option>
                                  <Select.Option value="不展示">隐藏</Select.Option>
                                </Select>
                              </Form.Item>
                            </Col>
                            <Col span={1} style={{ textAlign: 'center' }}>
                              <DeleteOutlined onClick={() => remove(name)} style={{ color: '#ff4d4f', cursor: 'pointer', fontSize: 16 }} title="删除" />
                            </Col>
                          </Row>
                        ))}
                        <Button type="dashed" onClick={() => add({ field_type: 'relation', display: '展示' })} block icon={<PlusOutlined />} style={{ marginTop: 8 }}>
                          添加节点关系
                        </Button>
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
                  <Form.Item name="order" label="排序">
                    <InputNumber min={1} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item name="field_type" label="类型">
                    <Select>
                      {editingItem?.type === 'relation' ? (
                        <Select.Option value="relation">关系类型</Select.Option>
                      ) : (
                        <>
                          <Select.Option value="string">文本</Select.Option>
                          <Select.Option value="textarea">文本域</Select.Option>
                          <Select.Option value="select">下拉单选</Select.Option>
                          <Select.Option value="number">数字</Select.Option>
                        </>
                      )}
                    </Select>
                  </Form.Item>
                </Col>
                <Col span={8}>
                  <Form.Item name="display" label="展示状态">
                    <Select>
                      <Select.Option value="展示">展示</Select.Option>
                      <Select.Option value="不展示">不展示</Select.Option>
                    </Select>
                  </Form.Item>
                </Col>
              </Row>
              {editingItem?.type === 'relation' && (
                <Form.Item
                  name="targetClassCode"
                  label="目标节点类别 (可选)"
                  tooltip="关系指向的节点类型编码，如 Symptom / Drug / Check；留空表示不限"
                >
                  <Input placeholder="如 Symptom / Drug / Check" />
                </Form.Item>
              )}
            </>
          )}
        </Form>
      </Modal>
    </Row>
  );
}
