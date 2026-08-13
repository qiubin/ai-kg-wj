import {
  AimOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  EditOutlined,
  FileTextOutlined,
  MinusOutlined,
  NodeIndexOutlined,
  PlusOutlined,
  SaveOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import {
  Badge,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Form,
  Input,
  Popconfirm,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Tabs,
  Tooltip,
  Typography,
  message,
} from 'antd';
import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  approveGraph,
  deleteKgNode,
  deleteKgRelationship,
  getGeneratedKnowledge,
  rejectGraph,
} from '../../api/knowledge';
import { listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';

const PALETTE = [
  { text: '#1677FF', bg: '#E6F4FF', border: '#91CAFF' }, // blue
  { text: '#52C41A', bg: '#F6FFED', border: '#B7EB8F' }, // green
  { text: '#FA8C16', bg: '#FFF7E6', border: '#FFD591' }, // orange
  { text: '#722ED1', bg: '#F9F0FF', border: '#D3ADF7' }, // purple
  { text: '#EB2F96', bg: '#FFF0F6', border: '#FFADD2' }, // magenta
  { text: '#13C2C2', bg: '#E6FFFB', border: '#87E8DE' }, // cyan
  { text: '#F5222D', bg: '#FFF1F0', border: '#FFA39E' }, // red
  { text: '#FAAD14', bg: '#FFFBE6', border: '#FFE58F' }, // gold
  { text: '#A0D911', bg: '#FCFFE6', border: '#EAFF8F' }, // lime
  { text: '#2F54EB', bg: '#F0F5FF', border: '#ADC6FF' }, // geekblue
];

const getCatColor = (cat: string) => {
  if (!cat) return PALETTE[0];
  let hash = 0;
  for (let i = 0; i < cat.length; i++) hash = cat.charCodeAt(i) + ((hash << 5) - hash);
  return PALETTE[Math.abs(hash) % PALETTE.length];
};

const formatTime = (v?: string) => (v ? String(v).replace('T', ' ').slice(0, 19) : '—');

function CatPill({ value }: { value: string }) {
  const c = getCatColor(value);
  return (
    <span style={{ padding: '2px 10px', borderRadius: 99, fontSize: 12, fontWeight: 600, background: c.bg, color: c.text, border: `1px solid ${c.border}` }}>
      {value}
    </span>
  );
}

// Backend exposes /knowledge/generated with two pools: kg_nodes/kg_relationships
// are the active graph; kg_pending_nodes/kg_pending_relationships are the
// pending review queue produced by extract. This page reads both, lets the
// user approve (→ active + indexed) or reject (→ removed) from the audit tab,
// and shows the active pool in the main graph view.
export function GraphData() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState(() => searchParams.get('tab') || 'audit');

  // Pending pool (audit tab)
  const [pendingNodes, setPendingNodes] = useState<any[]>([]);
  const [pendingRelations, setPendingRelations] = useState<any[]>([]);

  // Graph state (active pool)
  const [nodes, setNodes] = useState<any[]>([]);
  const [relations, setRelations] = useState<any[]>([]);
  const [activeCategories, setActiveCategories] = useState<string[]>([]);
  const [selectedNode, setSelectedNode] = useState<any>(null);

  // Documents (for source file names)
  const [docs, setDocs] = useState<DocumentItem[]>([]);

  // Audit drawer
  const [pendingDrawerOpen, setPendingDrawerOpen] = useState(false);
  const [selectedPendingNode, setSelectedPendingNode] = useState<any>(null);
  const [form] = Form.useForm();

  // Node ledger: show pending + active together, filterable by query conditions.
  const [inputValues, setInputValues] = useState({ keyword: '', nodeType: '', property: '', status: 'all' });
  const [queryFilters, setQueryFilters] = useState({ keyword: '', nodeType: '', property: '', status: 'all' });

  const chartRef = useRef<HTMLDivElement>(null);
  const chartInstance = useRef<echarts.ECharts | null>(null);

  async function fetchData() {
    try {
      const [generated, docList] = await Promise.all([getGeneratedKnowledge(), listDocuments()]);
      setNodes(generated.kg_nodes || []);
      setRelations(generated.kg_relationships || []);
      setPendingNodes(generated.kg_pending_nodes || []);
      setPendingRelations(generated.kg_pending_relationships || []);
      setActiveCategories(Array.from(new Set((generated.kg_nodes || []).map((n: any) => n.label).filter(Boolean))));
      setDocs(docList);
    } catch { /* leave empty */ }
  }

  useEffect(() => { fetchData(); }, []);

  const docMap = useMemo(() => Object.fromEntries(docs.map(d => [d.id, d])), [docs]);

  const connectionCount = useMemo(() => {
    const counts: Record<string, number> = {};
    relations.forEach(r => {
      counts[r.start_node_name] = (counts[r.start_node_name] || 0) + 1;
      counts[r.end_node_name] = (counts[r.end_node_name] || 0) + 1;
    });
    return counts;
  }, [relations]);

  const categorySummary = useMemo(() => {
    const map: Record<string, number> = {};
    nodes.forEach(n => { map[n.label] = (map[n.label] || 0) + 1; });
    return map;
  }, [nodes]);

  // All node instances (pending + active), deduped by id, newest first.
  const allNodes = useMemo(() => {
    const map = new Map<string, any>();
    [...pendingNodes, ...nodes].forEach(n => { if (n?.id) map.set(n.id, n); });
    return [...map.values()].sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
  }, [pendingNodes, nodes]);

  const filteredAllNodes = useMemo(() => {
    return allNodes.filter(n => {
      if (queryFilters.status !== 'all') {
        const want = queryFilters.status === 'active' ? 'active' : 'pending';
        if ((n.status || 'pending') !== want) return false;
      }
      if (queryFilters.keyword) {
        const kw = queryFilters.keyword.toLowerCase();
        if (!(n.name || '').toLowerCase().includes(kw) && !(n.doc_id || '').toLowerCase().includes(kw)) return false;
      }
      if (queryFilters.nodeType) {
        if (!(n.label || '').toLowerCase().includes(queryFilters.nodeType.toLowerCase())) return false;
      }
      if (queryFilters.property) {
        const propsStr = JSON.stringify(n.properties || {}).toLowerCase();
        if (!propsStr.includes(queryFilters.property.toLowerCase())) return false;
      }
      return true;
    });
  }, [allNodes, queryFilters]);

  const filteredNodes = useMemo(() => nodes.filter(n => activeCategories.includes(n.label)), [nodes, activeCategories]);
  const filteredRelations = useMemo(() =>
    relations.filter(r => {
      const src = nodes.find(n => n.name === r.start_node_name);
      const tgt = nodes.find(n => n.name === r.end_node_name);
      return src && tgt && activeCategories.includes(src.label) && activeCategories.includes(tgt.label);
    }), [relations, nodes, activeCategories]);

  // ECharts requires unique node ids AND names; merge same-name nodes
  // (different labels) at render time so the graph never crashes.
  const mergedNodes = useMemo(() => {
    const map = new Map<string, any>();
    filteredNodes.forEach(n => {
      const exist = map.get(n.name);
      if (exist) {
        exist.properties = { ...exist.properties, ...n.properties };
        if (!exist.labels.includes(n.label)) exist.labels.push(n.label);
      } else {
        map.set(n.name, { ...n, labels: [n.label], properties: { ...n.properties }, id: n.id });
      }
    });
    return [...map.values()];
  }, [filteredNodes]);

  const graphOption = useMemo(() => {
    const categories = Array.from(new Set(filteredNodes.map(n => n.label))).map(name => ({
      name,
      itemStyle: { color: getCatColor(name).text },
    }));

    const eNodes = mergedNodes.map(n => {
      const catIdx = categories.findIndex(c => c.name === n.labels[0]);
      const conn = connectionCount[n.name] || 0;
      const size = Math.min(24 + conn * 5, 58);
      const color = getCatColor(n.labels[0]).text;
      return {
        id: n.id || n.name, name: n.name, category: catIdx > -1 ? catIdx : 0, symbolSize: size,
        itemStyle: { color, borderColor: '#ffffff', borderWidth: 2, shadowBlur: 10, shadowColor: color + '66' },
        label: { show: true, color: '#475569', fontSize: conn > 3 ? 13 : 12, fontWeight: conn > 3 ? 'bold' as const : 'normal' as const, textBorderColor: '#fff', textBorderWidth: 2, textBorderType: 'solid' },
        properties: n.properties,
      };
    });

    const eLinks = filteredRelations.map(r => ({
      source: r.start_node_name, target: r.end_node_name,
      label: { show: true, formatter: r.relation_name, fontSize: 10, color: '#64748B', backgroundColor: '#F8FAFC', padding: [3, 8], borderRadius: 12, border: '1px solid #E2E8F0' },
      lineStyle: { width: 1.5, curveness: 0.2, color: '#CBD5E1' },
    }));

    return {
      backgroundColor: '#FAFBFD',
      tooltip: {
        trigger: 'item', backgroundColor: '#fff', borderColor: '#E2E8F0', borderWidth: 1, padding: [12, 16],
        textStyle: { color: '#1E293B', fontSize: 13 },
        shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.08)',
        formatter: (params: any) => {
          if (params.dataType === 'node') {
            const props = params.data.properties || {};
            const cat = categories[params.data.category]?.name || '';
            const c = getCatColor(cat).text;
            const propStr = Object.entries(props).map(([k, v]) => `<div style="margin-top:4px"><span style="color:#94A3B8;font-size:11px">${k}</span><br/><span style="color:#334155">${v}</span></div>`).join('');
            return `<div><b style="font-size:14px;color:#0F172A">${params.data.name}</b><br/><span style="display:inline-block;margin:4px 0;padding:2px 8px;border-radius:99px;background:${c}18;color:${c};font-size:11px;font-weight:600">${cat}</span>${propStr}</div>`;
          }
          return `<span style="color:#64748B">${params.data.source}</span> → <b style="color:#0E7490">${params.data.label.formatter}</b> → <span style="color:#64748B">${params.data.target}</span>`;
        },
      },
      legend: { show: false },
      series: [{
        type: 'graph', layout: 'force', data: eNodes, links: eLinks, categories, roam: true, draggable: true,
        label: { show: true, position: 'right', distance: 6, formatter: '{b}' },
        edgeSymbol: ['none', 'arrow'], edgeSymbolSize: [0, 6],
        lineStyle: { opacity: 0.5, curveness: 0.2 },
        emphasis: {
          focus: 'adjacency',
          label: { fontSize: 13, fontWeight: 'bold' as const, color: '#1E293B' },
          lineStyle: { width: 2, opacity: 0.9 },
          itemStyle: { shadowBlur: 20, borderWidth: 3 },
        },
        force: { repulsion: 350, edgeLength: [80, 180], gravity: 0.08, layoutAnimation: true },
      }],
    };
  }, [mergedNodes, filteredRelations, connectionCount]);

  useEffect(() => {
    if (activeTab !== 'graph' || !chartRef.current) return;
    if (!chartInstance.current) {
      chartInstance.current = echarts.init(chartRef.current, undefined, { renderer: 'canvas' });
      chartInstance.current.on('click', (params: any) => {
        if (params.dataType === 'node') {
          setSelectedNode(nodes.find(n => n.name === params.data.name) || null);
        }
      });
    }
    chartInstance.current.setOption(graphOption, true);
    const onResize = () => chartInstance.current?.resize();
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [graphOption, activeTab, nodes]);

  const handleApprove = async (record: any) => {
    try {
      const result = await approveGraph(record.doc_id, [record.id]);
      message.success(`节点 [${record.name}] 审核通过，已同步至图谱（${result.approved_nodes} 个节点 / ${result.approved_relationships} 条关系）`);
      setPendingDrawerOpen(false);
      await fetchData();
    } catch (err: any) {
      message.error(`审核失败：${err?.message || err}`);
    }
  };

  const handleReject = async (record: any) => {
    try {
      const result = await rejectGraph(record.doc_id, [record.id]);
      message.success(`节点 [${record.name}] 已废弃（清理 ${result.deleted_nodes} 节点 / ${result.deleted_relationships} 关系）`);
      setPendingDrawerOpen(false);
      await fetchData();
    } catch (err: any) {
      message.error(`废弃失败：${err?.message || err}`);
    }
  };

  const handleApproveAll = async () => {
    if (pendingNodes.length === 0) return;
    // Group by doc and approve each doc fully (node_ids omitted = all pending).
    const docIds = Array.from(new Set(pendingNodes.map((n: any) => n.doc_id)));
    let totalNodes = 0;
    let totalRels = 0;
    try {
      for (const docId of docIds) {
        const result = await approveGraph(docId);
        totalNodes += result.approved_nodes || 0;
        totalRels += result.approved_relationships || 0;
      }
      message.success(`已入库全部待审核数据（${totalNodes} 节点 / ${totalRels} 关系）`);
      await fetchData();
    } catch (err: any) {
      message.error(`入库失败：${err?.message || err}`);
    }
  };

  const handleRejectAll = async () => {
    if (pendingNodes.length === 0) return;
    const docId = pendingNodes[0].doc_id;
    try {
      const result = await rejectGraph(docId);
      message.success(`已废弃文档 [${docId}] 全部待审核数据（${result.deleted_nodes} 节点 / ${result.deleted_relationships} 关系）`);
      await fetchData();
    } catch (err: any) {
      message.error(`废弃失败：${err?.message || err}`);
    }
  };

  const handleDeleteNode = async (node: any) => {
    try {
      const result = await deleteKgNode(node.id);
      message.success(`节点 [${node.name}] 已删除（清理 ${result.deleted_kg_relationships} 条关联关系）`);
      setSelectedNode(null);
      await fetchData();
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  };

  const handleDeleteRelationship = async (rel: any) => {
    try {
      await deleteKgRelationship(rel.id);
      message.success('关系已删除');
      await fetchData();
    } catch (err: any) {
      message.error(`删除失败：${err?.response?.data?.detail || err?.message || err}`);
    }
  };

  const pendingRelationsByName = useMemo(() => {
    const map: Record<string, any[]> = {};
    pendingRelations.forEach((r: any) => {
      (map[r.start_node_name] ||= []).push({ ...r, direction: 'outbound', target: r.end_node_name });
      (map[r.end_node_name] ||= []).push({ ...r, direction: 'inbound', target: r.start_node_name });
    });
    return map;
  }, [pendingRelations]);

  const pendingColumns = [
    {
      title: '状态',
      width: 100,
      render: (_: any, r: any) =>
        r.status === 'active' ? (
          <Tag color="green" bordered={false} style={{ borderRadius: 99 }}>已入库</Tag>
        ) : (
          <Tag color="orange" bordered={false} style={{ borderRadius: 99 }}>待审核</Tag>
        ),
    },
    {
      title: '实体名称',
      dataIndex: 'name',
      width: 170,
      ellipsis: true,
      render: (v: string) => <Typography.Text strong style={{ fontSize: 14 }}>{v}</Typography.Text>,
    },
    {
      title: '类别',
      dataIndex: 'label',
      width: 110,
      render: (v: string) => <CatPill value={v || ''} />,
    },
    {
      title: '源文档',
      dataIndex: 'doc_id',
      ellipsis: true,
      width: 210,
      render: (docId: string) => {
        const doc = docMap[docId];
        return doc ? (
          <Tooltip title={doc.filename}>
            <Space size={6}>
              <FileTextOutlined style={{ color: '#0E7490' }} />
              <Typography.Text style={{ fontSize: 13 }}>{doc.filename}</Typography.Text>
            </Space>
          </Tooltip>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{docId}</Typography.Text>
        );
      },
    },
    {
      title: '关系数',
      width: 90,
      render: (_: any, r: any) => <Badge count={(pendingRelationsByName[r.name] || []).length} color="#0E7490" />,
    },
    {
      title: '提取时间',
      dataIndex: 'created_at',
      width: 160,
      render: (v: string) => <span style={{ color: '#64748B', fontSize: 12 }}>{formatTime(v)}</span>,
    },
    {
      title: '操作',
      width: 210,
      fixed: 'right' as const,
      render: (_: any, record: any) =>
        record.status === 'active' ? (
          <Popconfirm
            title={`删除节点 [${record.name}]?`}
            description="将同时清理所有关联关系与向量索引"
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={() => handleDeleteNode(record)}
          >
            <Button danger type="text" size="small" icon={<DeleteOutlined />}>删除</Button>
          </Popconfirm>
        ) : (
          <Space size={4}>
            <Button
              type="link"
              size="small"
              icon={<EditOutlined />}
              onClick={() => { setSelectedPendingNode(record); form.setFieldsValue(record.properties || {}); setPendingDrawerOpen(true); }}
            >
              审查
            </Button>
            <Button
              type="primary"
              size="small"
              icon={<CheckCircleOutlined />}
              style={{ background: '#0E7490', borderRadius: 99 }}
              onClick={() => handleApprove(record)}
            >
              入库
            </Button>
            <Popconfirm
              title="确定废弃此节点?"
              description="同时清理与之关联的孤立关系"
              okText="废弃"
              okType="danger"
              cancelText="取消"
              onConfirm={() => handleReject(record)}
            >
              <Button danger type="text" size="small" icon={<DeleteOutlined />}>废弃</Button>
            </Popconfirm>
          </Space>
        ),
    },
  ];

  const relationsOfSelected = useMemo(() => {
    if (!selectedNode) return [];
    return relations.filter(r => r.start_node_name === selectedNode.name || r.end_node_name === selectedNode.name)
      .map(r => ({
        id: r.id,
        direction: r.start_node_name === selectedNode.name ? 'outbound' : 'inbound',
        rel: r.relation_name,
        target: r.start_node_name === selectedNode.name ? r.end_node_name : r.start_node_name,
        targetLabel: nodes.find(n => n.name === (r.start_node_name === selectedNode.name ? r.end_node_name : r.start_node_name))?.label || '',
      }));
  }, [selectedNode, relations, nodes]);

  const toggleCategory = (cat: string) => {
    setActiveCategories(prev => prev.includes(cat) ? prev.filter(c => c !== cat) : [...prev, cat]);
  };

  const stats = [
    { title: '待审核节点', value: pendingNodes.length, color: '#D97706', icon: <EditOutlined /> },
    { title: '待审核关系', value: pendingRelations.length, color: '#EF4444', icon: <ShareAltOutlined /> },
    { title: '已入库节点', value: nodes.length, color: '#16A34A', icon: <NodeIndexOutlined /> },
    { title: '已入库关系', value: relations.length, color: '#0E7490', icon: <ShareAltOutlined /> },
  ];

  return (
    <div style={{ height: 'calc(100vh - 96px)', display: 'flex', flexDirection: 'column' }}>
      {/* Page header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 16, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>图谱节点实例</Typography.Title>
          <Typography.Text type="secondary">待审核节点人工审查入库，以及正式图谱可视化大盘</Typography.Text>
        </div>
        <Space>
          {pendingNodes.length > 0 && (
            <>
              <Popconfirm
                title="确定入库本批全部待审核数据?"
                description="将当前文档下所有未审核节点与关系转为正式图谱数据"
                okText="全部入库"
                cancelText="取消"
                onConfirm={handleApproveAll}
              >
                <Button type="primary" icon={<CheckCircleOutlined />} style={{ background: '#0E7490', borderRadius: 99 }}>
                  全部入库
                </Button>
              </Popconfirm>
              <Popconfirm
                title="确定废弃本批全部待审核数据?"
                description="将删除当前文档下所有未审核节点与关系"
                okText="全部废弃"
                okType="danger"
                cancelText="取消"
                onConfirm={handleRejectAll}
              >
                <Button danger icon={<DeleteOutlined />} style={{ borderRadius: 99 }}>全部废弃</Button>
              </Popconfirm>
            </>
          )}
        </Space>
      </div>

      {/* Stats */}
      <Row gutter={16} style={{ marginBottom: 16 }}>
        {stats.map(s => (
          <Col span={6} key={s.title}>
            <Card size="small" styles={{ body: { padding: '14px 20px' } }}>
              <Statistic
                title={s.title}
                value={s.value}
                prefix={<span style={{ color: s.color }}>{s.icon}</span>}
                valueStyle={{ color: '#0F172A', fontWeight: 600 }}
              />
            </Card>
          </Col>
        ))}
      </Row>

      {/* Main card with tabs */}
      <Card
        style={{ flex: 1, overflow: 'hidden', borderRadius: 12, border: '1px solid #E5E7EB' }}
        styles={{ body: { padding: 0, height: '100%', display: 'flex', flexDirection: 'column' } }}
      >
        <Tabs
          activeKey={activeTab}
          onChange={key => { setActiveTab(key); setSelectedNode(null); setSearchParams({ tab: key }, { replace: true }); }}
          style={{ padding: '0 24px', flexShrink: 0 }}
          tabBarStyle={{ marginBottom: 0 }}
          items={[
            { key: 'audit', label: <><Badge count={pendingNodes.length} size="small" style={{ marginRight: 4 }} />节点台账</> },
            { key: 'graph', label: '正式图谱大盘' },
          ]}
        />

        <div style={{ flex: 1, overflow: 'hidden', position: 'relative', borderTop: '1px solid #F1F5F9' }}>
          {/* ── AUDIT TAB ── */}
          {activeTab === 'audit' && (
            <div style={{ padding: 20, height: '100%', overflowY: 'auto' }}>
              {/* Toolbar */}
              <div style={{ padding: '14px 16px', background: '#F8FAFC', border: '1px solid #E2E8F0', borderRadius: 12, marginBottom: 16 }}>
                <Space size="middle" wrap style={{ width: '100%' }}>
                  <Input
                    placeholder="关键字 / 节点名称"
                    style={{ width: 200, borderRadius: 99 }}
                    value={inputValues.keyword}
                    onChange={e => setInputValues(prev => ({ ...prev, keyword: e.target.value }))}
                    allowClear
                  />
                  <Input
                    placeholder="节点类型 (如疾病/药品)"
                    style={{ width: 180, borderRadius: 99 }}
                    value={inputValues.nodeType}
                    onChange={e => setInputValues(prev => ({ ...prev, nodeType: e.target.value }))}
                    allowClear
                  />
                  <Input
                    placeholder="包含属性"
                    style={{ width: 160, borderRadius: 99 }}
                    value={inputValues.property}
                    onChange={e => setInputValues(prev => ({ ...prev, property: e.target.value }))}
                    allowClear
                  />
                  <Select
                    placeholder="状态"
                    style={{ width: 130 }}
                    value={inputValues.status}
                    onChange={val => setInputValues(prev => ({ ...prev, status: val }))}
                    options={[
                      { value: 'all', label: '全部状态' },
                      { value: 'pending', label: '待审核' },
                      { value: 'active', label: '已入库' },
                    ]}
                  />
                  <Button type="primary" style={{ background: '#0E7490', borderRadius: 99 }} onClick={() => setQueryFilters(inputValues)}>
                    查询
                  </Button>
                  <Button
                    style={{ borderRadius: 99 }}
                    onClick={() => { const def = { keyword: '', nodeType: '', property: '', status: 'all' }; setInputValues(def); setQueryFilters(def); }}
                  >
                    重置
                  </Button>
                </Space>
              </div>

              {/* Table header */}
              <div style={{ marginBottom: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <Space size={12}>
                  <Typography.Title level={5} style={{ margin: 0 }}>图谱节点台账</Typography.Title>
                  <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                    共 {filteredAllNodes.length} 个节点实例 / {pendingRelations.length} 条待审核关系
                  </Typography.Text>
                </Space>
              </div>

              {filteredAllNodes.length === 0 ? (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="暂无节点数据。在「文档管理」提取图谱后，会出现在这里等待人工审核。"
                  style={{ padding: '72px 0' }}
                />
              ) : (
                <Table
                  columns={pendingColumns}
                  dataSource={filteredAllNodes}
                  rowKey="id"
                  className="borderless-table"
                  pagination={{ defaultPageSize: 10, showSizeChanger: true, showTotal: total => `共 ${total} 条` }}
                  scroll={{ y: 'calc(100vh - 430px)' }}
                />
              )}
            </div>
          )}

          {/* Audit Drawer */}
          <Drawer
            title={
              <Space size={8}>
                <Typography.Text strong style={{ fontSize: 16 }}>节点溯源审查</Typography.Text>
                <Tag color="orange" bordered={false} style={{ borderRadius: 99 }}>待审核</Tag>
              </Space>
            }
            width={760}
            placement="right"
            onClose={() => setPendingDrawerOpen(false)}
            open={pendingDrawerOpen}
            extra={
              <Button
                type="primary"
                icon={<SaveOutlined />}
                style={{ background: '#0E7490', borderRadius: 99 }}
                onClick={() => selectedPendingNode && handleApprove(selectedPendingNode)}
              >
                保存并入池
              </Button>
            }
            styles={{ body: { padding: 0 } }}
          >
            {selectedPendingNode && (
              <Row style={{ height: '100%' }}>
                <Col span={11} style={{ padding: 24, borderRight: '1px solid #F1F5F9', overflowY: 'auto', height: '100%' }}>
                  <Descriptions
                    bordered
                    size="small"
                    column={1}
                    labelStyle={{ width: 100, background: '#F8FAFC' }}
                    style={{ marginBottom: 24 }}
                  >
                    <Descriptions.Item label="实体名称"><b>{selectedPendingNode.name}</b></Descriptions.Item>
                    <Descriptions.Item label="类别"><CatPill value={selectedPendingNode.label || ''} /></Descriptions.Item>
                    <Descriptions.Item label="源文档">
                      <span style={{ color: '#475569' }}>{docMap[selectedPendingNode.doc_id]?.filename || selectedPendingNode.doc_id}</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="提取时间">
                      <span style={{ color: '#94A3B8' }}>{formatTime(selectedPendingNode.created_at)}</span>
                    </Descriptions.Item>
                  </Descriptions>

                  <Typography.Text strong style={{ display: 'block', marginBottom: 12 }}>节点属性（可修改）</Typography.Text>
                  <Form layout="vertical" form={form}>
                    {Object.keys(selectedPendingNode.properties || {}).map(key => (
                      <Form.Item key={key} name={key} label={key} style={{ marginBottom: 12 }}>
                        <Input.TextArea autoSize={{ minRows: 1, maxRows: 4 }} style={{ fontSize: 13, borderRadius: 10 }} />
                      </Form.Item>
                    ))}
                    {Object.keys(selectedPendingNode.properties || {}).length === 0 && (
                      <div style={{ color: '#CBD5E1', fontSize: 13 }}>暂无属性</div>
                    )}
                  </Form>
                </Col>

                <Col span={13} style={{ padding: 24, overflowY: 'auto', height: '100%', background: '#F8FAFC' }}>
                  <Typography.Text strong style={{ display: 'block', marginBottom: 12, color: '#0E7490' }}>
                    关联关系（{pendingRelationsByName[selectedPendingNode.name]?.length || 0}）
                  </Typography.Text>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {(pendingRelationsByName[selectedPendingNode.name] || []).length === 0 ? (
                      <div style={{ background: '#fff', padding: 24, borderRadius: 10, border: '1px solid #E2E8F0', textAlign: 'center', color: '#94A3B8', fontSize: 13 }}>
                        此节点未挂载待审核关系
                      </div>
                    ) : (
                      (pendingRelationsByName[selectedPendingNode.name] || []).map((r: any, i: number) => {
                        const targetCat = pendingNodes.find(n => n.name === r.target)?.label || '';
                        const tc = getCatColor(targetCat);
                        return (
                          <div key={i} style={{ background: '#fff', padding: '12px 14px', borderRadius: 10, border: '1px solid #E2E8F0' }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                              <Tag
                                color={r.direction === 'outbound' ? 'blue' : 'orange'}
                                bordered={false}
                                style={{ borderRadius: 99, fontSize: 11, marginRight: 0 }}
                              >
                                {r.direction === 'outbound' ? '→ 出' : '← 入'}
                              </Tag>
                              <Typography.Text style={{ fontSize: 13, color: '#475569' }}>
                                {r.start_node_name} <span style={{ color: '#0E7490', fontWeight: 600 }}>— {r.relation_name} →</span> {r.end_node_name}
                              </Typography.Text>
                            </div>
                            {targetCat && (
                              <span style={{ display: 'inline-block', marginTop: 8, padding: '1px 8px', borderRadius: 99, fontSize: 11, fontWeight: 600, background: tc.bg, color: tc.text, border: `1px solid ${tc.border}` }}>
                                {targetCat}
                              </span>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                  <div style={{ marginTop: 16, color: '#94A3B8', fontSize: 12 }}>
                    来源文档：{docMap[selectedPendingNode.doc_id]?.filename || selectedPendingNode.doc_id}
                  </div>
                </Col>
              </Row>
            )}
          </Drawer>

          {/* ── GRAPH TAB ── */}
          {activeTab === 'graph' && (
            <Row style={{ height: '100%' }} gutter={0}>
              {/* Left Filter Panel */}
              <Col style={{ width: 210, height: '100%', borderRight: '1px solid #E2E8F0', background: '#fff', display: 'flex', flexDirection: 'column', flexShrink: 0 }}>
                <div style={{ padding: '16px 16px 8px', borderBottom: '1px solid #F1F5F9' }}>
                  <Typography.Text strong style={{ fontSize: 13 }}>节点类型过滤</Typography.Text>
                </div>
                <div style={{ flex: 1, padding: '8px 12px', overflowY: 'auto' }}>
                  {Object.entries(categorySummary).map(([cat, count]) => {
                    const active = activeCategories.includes(cat);
                    const c = getCatColor(cat);
                    return (
                      <div key={cat} onClick={() => toggleCategory(cat)} style={{
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                        padding: '8px 10px', borderRadius: 10, marginBottom: 4, cursor: 'pointer', transition: 'all 0.15s',
                        background: active ? c.bg : 'transparent',
                        border: `1px solid ${active ? c.border : 'transparent'}`,
                        opacity: active ? 1 : 0.45,
                      }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                          <span style={{ width: 10, height: 10, borderRadius: '50%', background: c.text, flexShrink: 0 }} />
                          <span style={{ fontSize: 13, fontWeight: 500, color: active ? c.text : '#64748B' }}>{cat}</span>
                        </div>
                        <span style={{ fontSize: 11, background: active ? c.text : '#CBD5E1', color: '#fff', borderRadius: 99, padding: '1px 7px', fontWeight: 600 }}>{count}</span>
                      </div>
                    );
                  })}
                  {Object.keys(categorySummary).length === 0 && (
                    <div style={{ color: '#94A3B8', fontSize: 13, padding: '20px 0', textAlign: 'center' }}>暂无节点类型</div>
                  )}
                  <div style={{ marginTop: 16, padding: '12px 10px', borderRadius: 10, background: '#F8FAFC', border: '1px solid #F1F5F9' }}>
                    <div style={{ fontSize: 12, color: '#94A3B8', marginBottom: 6 }}>图谱概览</div>
                    <div style={{ fontSize: 13, color: '#475569' }}>{filteredNodes.length} 个节点</div>
                    <div style={{ fontSize: 13, color: '#475569' }}>{filteredRelations.length} 条关系</div>
                  </div>
                </div>
                <div style={{ padding: '12px', borderTop: '1px solid #F1F5F9' }}>
                  <Button size="small" block style={{ borderRadius: 99 }} onClick={() => setActiveCategories(Object.keys(categorySummary))}>
                    全部显示
                  </Button>
                </div>
              </Col>

              {/* Center: Chart Canvas */}
              <Col style={{ flex: 1, height: '100%', position: 'relative', background: '#F8FAFC', overflow: 'hidden' }}>
                {/* Toolbar */}
                <div style={{ position: 'absolute', top: 16, right: 16, zIndex: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
                  {[
                    { icon: <PlusOutlined />, tip: '放大', action: () => chartInstance.current?.dispatchAction({ type: 'graphRoam', zoom: 1.2 }) },
                    { icon: <MinusOutlined />, tip: '缩小', action: () => chartInstance.current?.dispatchAction({ type: 'graphRoam', zoom: 0.8 }) },
                    { icon: <AimOutlined />, tip: '居中还原', action: () => chartInstance.current?.dispatchAction({ type: 'restore' }) },
                  ].map(({ icon, tip, action }) => (
                    <Tooltip key={tip} title={tip} placement="left">
                      <Button
                        size="small"
                        icon={icon}
                        onClick={action}
                        style={{ width: 32, height: 32, padding: 0, background: '#fff', border: '1px solid #E2E8F0', borderRadius: 10, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}
                      />
                    </Tooltip>
                  ))}
                </div>
                <div ref={chartRef} style={{ width: '100%', height: '100%' }} />
              </Col>

              {/* Right: Node Detail Panel */}
              <Col style={{ width: selectedNode ? 290 : 0, height: '100%', borderLeft: selectedNode ? '1px solid #E2E8F0' : 'none', background: '#fff', overflow: 'hidden', transition: 'width 0.25s ease', flexShrink: 0, display: 'flex', flexDirection: 'column' }}>
                {selectedNode && (() => {
                  const cat = selectedNode.label || '';
                  const c = getCatColor(cat);
                  const nodeColor = c.text;
                  return (
                    <>
                      <div style={{ padding: 20, borderBottom: '1px solid #F1F5F9' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                          <div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                              <span style={{ width: 12, height: 12, borderRadius: '50%', background: nodeColor, display: 'inline-block' }} />
                              <CatPill value={cat} />
                            </div>
                            <Typography.Title level={5} style={{ margin: 0 }}>{selectedNode.name}</Typography.Title>
                          </div>
                          <Space size={4}>
                            <Popconfirm
                              title={`删除节点 [${selectedNode.name}]?`}
                              description="将同时清理所有关联关系与向量索引"
                              okText="删除"
                              okType="danger"
                              cancelText="取消"
                              onConfirm={() => handleDeleteNode(selectedNode)}
                            >
                              <Button type="text" size="small" danger icon={<DeleteOutlined />} />
                            </Popconfirm>
                            <Button type="text" size="small" style={{ color: '#94A3B8' }} onClick={() => setSelectedNode(null)}>✕</Button>
                          </Space>
                        </div>
                      </div>
                      <div style={{ flex: 1, overflowY: 'auto', padding: 20 }}>
                        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>节点属性</Typography.Text>
                        <div style={{ background: '#F8FAFC', borderRadius: 10, padding: '12px 14px', marginBottom: 20 }}>
                          {Object.entries(selectedNode.properties || {}).map(([k, v]) => (
                            <div key={k} style={{ marginBottom: 8, lineHeight: 1.5 }}>
                              <div style={{ fontSize: 11, color: '#94A3B8' }}>{k}</div>
                              <div style={{ fontSize: 13, color: '#334155' }}>{String(v)}</div>
                            </div>
                          ))}
                          {Object.keys(selectedNode.properties || {}).length === 0 && <div style={{ color: '#CBD5E1', fontSize: 13 }}>暂无属性</div>}
                        </div>
                        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>关联关系 ({relationsOfSelected.length})</Typography.Text>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                          {relationsOfSelected.map((r: any, i: number) => {
                            const tc = getCatColor(r.targetLabel);
                            return (
                              <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '8px 10px', borderRadius: 10, border: '1px solid #F1F5F9', background: '#FAFAFA', cursor: 'pointer' }}
                                onClick={() => setSelectedNode(nodes.find(n => n.name === r.target) || null)}>
                                <span style={{ fontSize: 11, color: r.direction === 'outbound' ? '#2563EB' : '#D97706', fontWeight: 600, width: 16 }}>{r.direction === 'outbound' ? '→' : '←'}</span>
                                <span style={{ flex: 1, fontSize: 12 }}>
                                  <span style={{ color: '#64748B' }}>{r.rel}</span>
                                  <span style={{ fontWeight: 600, color: '#0F172A', marginLeft: 4 }}>{r.target}</span>
                                </span>
                                <span style={{ padding: '1px 6px', borderRadius: 99, fontSize: 10, fontWeight: 600, background: tc.bg, color: tc.text, border: `1px solid ${tc.border}` }}>{r.targetLabel}</span>
                                <Popconfirm
                                  title="删除此关系?"
                                  onConfirm={(e) => { e?.stopPropagation?.(); handleDeleteRelationship(r); }}
                                  onCancel={(e) => e?.stopPropagation?.()}
                                  okText="删除"
                                  okType="danger"
                                  cancelText="取消"
                                >
                                  <Button type="text" size="small" danger icon={<DeleteOutlined />} onClick={(e) => e.stopPropagation()} />
                                </Popconfirm>
                              </div>
                            );
                          })}
                          {relationsOfSelected.length === 0 && <div style={{ color: '#CBD5E1', fontSize: 13 }}>暂无关联关系</div>}
                        </div>
                      </div>
                    </>
                  );
                })()}
              </Col>
            </Row>
          )}
        </div>
      </Card>
    </div>
  );
}
