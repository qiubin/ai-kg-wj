import {
  CloudUploadOutlined,
  FileTextOutlined,
  NodeIndexOutlined,
  SafetyCertificateOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import {
  Button,
  Card,
  Col,
  Empty,
  Form,
  Row,
  Segmented,
  Statistic,
  Table,
  Typography,
  message,
} from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  createKgRelationship,
  deleteKgNode,
  deleteKgRelationship,
  getDiseaseKnowledge,
  getGeneratedKnowledge,
  listKnowledgeTemplates,
  mergeGraphNodes,
  syncGraphToBusiness,
  updateKgNode,
  updateKgRelationship,
  GraphSyncResult,
  KnowledgeTemplate,
  type DiseaseKnowledge,
} from '../../api/knowledge';
import { NodeAiReviewDialog, type NodeReviewScope, type ReviewableNode } from './NodeAiReview';
import { PendingReviewPanel } from './PendingReviewPanel';
import { listDocuments } from '../../api/documents';
import type { DocumentItem } from '../../types';
import type { RelationPropertyDefinition } from '../../utils/graphRelationProperties';
import {
  DEFAULT_FILTERS,
  errorText,
  relationPropertyValues,
  riskRank,
  storedScore,
  type MergeNodeRow,
  CUSTOM_RELATION,
} from './graph/constants';
import { FilterToolbar } from './graph/FilterToolbar';
import { buildNodeTableColumns } from './graph/nodeTableColumns';
import { NodeReviewDrawer } from './graph/NodeReviewDrawer';
import { SourceViewModal, useSourceView } from './graph/SourceViewModal';
import { EditRelationModal, MergeNodesModal, NewRelationPropertiesModal, SyncResultModal } from './graph/GraphModals';
import { useGraphMeta } from './graph/useGraphMeta';
import { toolbarSyncConfirm } from './graph/toolbarSyncConfirm';
import type { DiseaseKnowledgeSection } from './DiseaseKnowledgePanel';

export function GraphData() {
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedDocId = searchParams.get('doc_id') || undefined;
  const viewMode = searchParams.get('view') === 'pending' ? 'pending' : 'assets';
  // Graph nodes & relationships
  const [nodes, setNodes] = useState<any[]>([]);
  const [relations, setRelations] = useState<any[]>([]);

  // Documents & Graph Templates
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [templates, setTemplates] = useState<KnowledgeTemplate[]>([]);
  const [loading, setLoading] = useState(false);

  // Edit / Review Drawer
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedNode, setSelectedNode] = useState<any>(null);
  const [drawerTab, setDrawerTab] = useState<'info' | 'relations' | DiseaseKnowledgeSection>('info');
  const [aiReviewScope, setAiReviewScope] = useState<NodeReviewScope>();
  const [diseaseKnowledge, setDiseaseKnowledge] = useState<DiseaseKnowledge | null>(null);
  const [diseaseKnowledgeError, setDiseaseKnowledgeError] = useState<string | null>(null);
  const [savingDrawer, setSavingDrawer] = useState(false);
  const [editingRelId, setEditingRelId] = useState<string | null>(null);
  const [newRelPropertiesOpen, setNewRelPropertiesOpen] = useState(false);
  const [savingRelationship, setSavingRelationship] = useState(false);
  const [mergeCandidates, setMergeCandidates] = useState<MergeNodeRow[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState<string>('');
  const [mergeAlsoSynonym, setMergeAlsoSynonym] = useState(true);
  const [merging, setMerging] = useState(false);
  const { sourceView, setSourceView, openSourceView } = useSourceView();

  const [drawerForm] = Form.useForm();
  const [newRelForm] = Form.useForm();
  const [newRelPropertiesForm] = Form.useForm();
  const [editRelForm] = Form.useForm();
  const newRelDirection = Form.useWatch('direction', newRelForm) || 'outbound';
  const newRelTargetId = Form.useWatch('target_node_id', newRelForm);
  const newRelType = Form.useWatch('relation_type', newRelForm);

  // Selection
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);

  // Filter conditions: 疾病类是图谱的主实体与审核入口，默认只看疾病，
  // 清空类型即回到全部类别。
  const [inputValues, setInputValues] = useState(DEFAULT_FILTERS);
  const [queryFilters, setQueryFilters] = useState(DEFAULT_FILTERS);
  useEffect(() => {
    const filters = linkedDocId ? { ...DEFAULT_FILTERS, docId: linkedDocId, nodeType: undefined } : DEFAULT_FILTERS;
    setInputValues(filters);
    setQueryFilters(filters);
    setSelectedRowKeys([]);
  }, [linkedDocId]);

  // Sync state
  const [bizSyncing, setBizSyncing] = useState(false);
  const [bizSyncResult, setBizSyncResult] = useState<GraphSyncResult | null>(null);
  const [syncStats, setSyncStats] = useState<{ synced_nodes_count?: number; synced_relationships_count?: number }>({});

  async function fetchData() {
    setLoading(true);
    try {
      const [generated, docList, tpls] = await Promise.all([
        getGeneratedKnowledge(),
        listDocuments(),
        listKnowledgeTemplates('graph'),
      ]);
      setNodes(generated.kg_nodes || []);
      setRelations(generated.kg_relationships || []);
      setDocs(docList);
      setTemplates(tpls);
      setSyncStats(generated.sync_stats || {});
    } catch {
      message.error('加载图谱数据失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { fetchData(); }, []);

  const docMap = useMemo(() => Object.fromEntries(docs.map(d => [d.id, d])), [docs]);
  const diseaseNodeId = drawerOpen && String(selectedNode?.label || '').toLowerCase() === 'disease'
    ? selectedNode.id as string
    : undefined;

  useEffect(() => {
    setDiseaseKnowledge(null);
    setDiseaseKnowledgeError(null);
    if (!diseaseNodeId) return;
    const request = new AbortController();
    getDiseaseKnowledge(diseaseNodeId, request.signal)
      .then(data => {
        if (!request.signal.aborted) setDiseaseKnowledge(data);
      })
      .catch(error => {
        if (!request.signal.aborted) setDiseaseKnowledgeError(errorText(error));
      });
    return () => request.abort();
  }, [diseaseNodeId, relations]);

  // All node instances deduped by id.
  // 排序：疾病类置前（图谱以疾病为主实体，审核从疾病切入），类内保持
  // 后端审核优先级口径（可疑项优先，同级时间倒序）。
  const allNodes = useMemo(() => {
    const map = new Map<string, any>();
    nodes.forEach(n => { if (n?.id) map.set(n.id, n); });
    return [...map.values()].sort((a, b) => {
      const diseaseFirst = (String(a?.label || '').toLowerCase() === 'disease' ? 0 : 1)
        - (String(b?.label || '').toLowerCase() === 'disease' ? 0 : 1);
      if (diseaseFirst !== 0) return diseaseFirst;
      const risk = riskRank(a) - riskRank(b);
      if (risk !== 0) return risk;
      return String(b.created_at || '').localeCompare(String(a.created_at || ''));
    });
  }, [nodes]);

  const { relationOptionsFor, labelToNameMap, nodeTypeOptions } = useGraphMeta(templates, allNodes);

  const newRelTarget = allNodes.find(node => node.id === newRelTargetId);
  const newRelOptions = newRelTarget && selectedNode
    ? relationOptionsFor(
      newRelDirection === 'outbound' ? selectedNode.label : newRelTarget.label,
      newRelDirection === 'outbound' ? newRelTarget.label : selectedNode.label,
    )
    : [];
  const newRelDefinition = newRelOptions.find(relation => relation.code === newRelType);



  // Combined relations map by node name (legacy: display-only fallbacks)
  const relationsByNodeName = useMemo(() => {
    const map: Record<string, any[]> = {};
    relations.forEach((r: any) => {
      (map[r.start_node_name] ||= []).push({ ...r, direction: 'outbound', target: r.end_node_name });
      (map[r.end_node_name] ||= []).push({ ...r, direction: 'inbound', target: r.start_node_name });
    });
    return map;
  }, [relations]);

  // Relations indexed by node ID: the source of truth for the review drawer.
  // 同名异类节点（如「头痛」同时存在 Symptom 与 Alias 两个实例）按名字索引
  // 会拿错端点类别，关系表端点存的是节点 id，按 id 匹配才是正确语义。
  const relationsByNodeId = useMemo(() => {
    const map: Record<string, any[]> = {};
    relations.forEach((r: any) => {
      (map[r.start_node_id] ||= []).push({ ...r, direction: 'outbound' });
      (map[r.end_node_id] ||= []).push({ ...r, direction: 'inbound' });
    });
    return map;
  }, [relations]);

  const avgNodeCoverage = useMemo(() => {
    if (allNodes.length === 0) return 100;
    const sum = allNodes.reduce((acc, n) => acc + storedScore(n), 0);
    return Math.round(sum / allNodes.length);
  }, [allNodes]);

  const filteredAllNodes = useMemo(() => {
    return allNodes.filter(n => {
      if (queryFilters.status === 'synced' && !n.is_synced) return false;
      if (queryFilters.status === 'unsynced' && n.is_synced) return false;
      // 源文档精确筛选：与关键字、类型是 AND 关系，用于定位某篇文档的某类实体。
      if (queryFilters.docId && n.doc_id !== queryFilters.docId) return false;
      if (queryFilters.keyword) {
        // 定位实体用：只匹配节点名称；文档维度交给左侧「源文档」下拉，
        // 避免同一个输入框同时承担两种语义。
        const kw = queryFilters.keyword.toLowerCase();
        if (!(n.name || '').toLowerCase().includes(kw)) return false;
      }
      if (queryFilters.nodeType) {
        if ((n.label || '').toLowerCase() !== queryFilters.nodeType.toLowerCase()) return false;
      }
      return true;
    });
  }, [allNodes, queryFilters]);

  const selectedGraphNodes = (allNodes as MergeNodeRow[]).filter(node => selectedRowKeys.includes(node.id));

  const showAiScope = (nodesToReview: ReviewableNode[], title?: string) => {
    if (nodesToReview.length) setAiReviewScope({
      title,
      nodes: nodesToReview.map(node => ({
        ...node,
        documentName: node.doc_id ? docMap[node.doc_id]?.filename : undefined,
      })),
    });
  };

  // Open Drawer to review/edit any node
  const openNodeDrawer = (record: {
    id: string;
    name?: string;
    label?: string;
    code?: string;
    dict_term_code?: string;
    dict_code?: string;
    dict_name?: string;
    properties?: Record<string, unknown>;
  }) => {
    setSelectedNode(record);
    setDrawerTab('info');
    const propsList = Object.entries(record.properties || {}).map(([key, value]) => ({ key, value: String(value) }));
    drawerForm.setFieldsValue({
      name: record.name || '',
      label: record.label || '',
      // 编码回填：字典标准编码（Oracle AC 匹配）优先，手工 code 兜底。
      code: String(record.dict_term_code || '').trim() || record.code || '',
      properties: propsList,
    });
    newRelForm.resetFields();
    setEditingRelId(null);
    setDrawerOpen(true);
  };

  // Single "保存" action
  const handleSaveOnly = async () => {
    if (!selectedNode) return;
    try {
      setSavingDrawer(true);
      const values = await drawerForm.validateFields();
      const propsMap: Record<string, string> = {};
      (values.properties || []).forEach((p: any) => {
        if (p && p.key && p.key.trim()) {
          propsMap[p.key.trim()] = p.value || '';
        }
      });

      await updateKgNode(selectedNode.id, {
        name: values.name,
        label: values.label,
        code: values.code,
        properties: propsMap,
      });

      message.success('保存成功');
      setDrawerOpen(false);
      await fetchData();
    } catch (err: any) {
      message.error(`保存失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setSavingDrawer(false);
    }
  };

  // Add relationship from drawer
  const handleAddRelationship = async () => {
    if (!selectedNode || savingRelationship) return;
    try {
      const vals = await newRelForm.validateFields();
      const targetNode = allNodes.find(n => n.id === vals.target_node_id);
      if (!targetNode) {
        message.warning('请选择目标节点');
        return;
      }
      const isOutbound = vals.direction === 'outbound';
      const definition = newRelOptions.find(relation => relation.code === vals.relation_type);
      const customName = String(vals.relation_name || '').trim();
      if (!definition && (vals.relation_type !== CUSTOM_RELATION || !customName)) {
        message.warning('请选择关系类型或填写自定义关系名称');
        return;
      }
      setSavingRelationship(true);
      await createKgRelationship({
        doc_id: selectedNode.doc_id,
        start_node_id: isOutbound ? selectedNode.id : targetNode.id,
        start_node_name: isOutbound ? selectedNode.name : targetNode.name,
        end_node_id: isOutbound ? targetNode.id : selectedNode.id,
        end_node_name: isOutbound ? targetNode.name : selectedNode.name,
        relation_type: definition?.code || customName,
        relation_name: definition ? definition.name || definition.code : customName,
        properties: relationPropertyValues(definition?.properties || [], newRelForm.getFieldValue('properties')),
        status: 'active',
      });
      message.success('已添加关联关系');
      newRelForm.resetFields();
      await fetchData();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(`添加关系失败：${errorText(err)}`);
    } finally {
      setSavingRelationship(false);
    }
  };

  const handleUpdateRelationship = async (
    relation: { id: string; properties?: Record<string, unknown> }, fields: RelationPropertyDefinition[],
  ) => {
    if (savingRelationship) return;
    try {
      const values = await editRelForm.validateFields();
      setSavingRelationship(true);
      await updateKgRelationship(relation.id, {
        relation_name: values.relation_name.trim(),
        ...(fields.length && { properties: relationPropertyValues(fields, values.properties, relation.properties) }),
      });
      message.success('关联关系已更新');
      setEditingRelId(null);
      await fetchData();
    } catch (err) {
      if (!(err && typeof err === 'object' && 'errorFields' in err)) message.error(`更新关系失败：${errorText(err)}`);
    } finally {
      setSavingRelationship(false);
    }
  };

  // ── 入图资格（后端 status）──
  // 状态只有一态：active=已入图。挂不上的节点在落库阶段就被拒绝删除，
  // 不会再以“未挂接”的形式留在库里（见 knowledge_center_service._persist_graph）。

  // Sync execution
  const executeSync = async (nodeIds?: string[]) => {
    setBizSyncing(true);
    try {
      message.loading({ content: '正在同步图谱节点实例及关联数据到业务库…', key: 'kg_biz_sync', duration: 0 });
      const res = await syncGraphToBusiness(nodeIds ? { node_ids: nodeIds } : {});
      setBizSyncResult(res);
      message.destroy('kg_biz_sync');
      message.success(`图谱同步完成：节点新增 ${res.inserted_nodes} / 更新 ${res.updated_nodes}，关系新增 ${res.inserted_relationships} / 更新 ${res.updated_relationships}`);
      setSelectedRowKeys([]);
      await fetchData();
    } catch (err: any) {
      message.destroy('kg_biz_sync');
      message.error(`同步失败：${err?.response?.data?.detail || err?.message || err}`);
    } finally {
      setBizSyncing(false);
    }
  };

  // Toolbar "同步" button handler
  const handleToolbarSync = () => toolbarSyncConfirm({ selectedRowKeys, filteredAllNodes, allNodes, executeSync });

  /** 工具栏"合并"入口：勾选 ≥2 个同类型节点后打开，从勾选集取候选。 */
  const openMergeModal = () => {
    const picked = (allNodes as MergeNodeRow[]).filter(n => selectedRowKeys.includes(n.id));
    const labels = new Set(picked.map(n => n.label));
    if (picked.length < 2) {
      message.warning('请先勾选至少 2 个要合并的节点');
      return;
    }
    if (labels.size > 1) {
      message.warning('只能合并同类型节点（当前勾选包含多种类型）');
      return;
    }
    setMergeCandidates(picked);
    setMergeTargetId('');
    setMergeAlsoSynonym(true);
  };

  const handleMergeNodes = async () => {
    const sources = mergeCandidates.filter(n => n.id !== mergeTargetId);
    if (!mergeTargetId || sources.length === 0) return;
    setMerging(true);
    let ok = 0;
    let migrated = 0;
    let synonymAdded = false;
    try {
      for (const src of sources) {
        const res = await mergeGraphNodes(src.id, mergeTargetId, mergeAlsoSynonym);
        ok += 1;
        migrated += res.migrated_relationships;
        synonymAdded = synonymAdded || res.dict_synonym_added;
      }
      message.success(`已合并 ${ok} 个节点（迁移关系 ${migrated} 条${synonymAdded ? '，同义词已记入字典' : ''}）`);
      const mergedIds = new Set(sources.map(s => s.id));
      setMergeCandidates([]);
      setSelectedRowKeys(prev => prev.filter(k => !mergedIds.has(String(k))));
      await fetchData();
    } catch (err: unknown) {
      message.error(`合并失败（已完成 ${ok}/${sources.length}）：${errorText(err)}`);
      await fetchData();
    } finally {
      setMerging(false);
    }
  };

  const handleDeleteNode = async (node: any) => {
    try {
      const result = await deleteKgNode(node.id);
      message.success(`节点 [${node.name}] 已删除（清理 ${result.deleted_kg_relationships} 条关联关系）`);
      setSelectedRowKeys(prev => prev.filter(k => k !== node.id));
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

  const columns = buildNodeTableColumns({
    labelToNameMap,
    docMap,
    relationsByNodeName,
    openSourceView,
    openNodeDrawer,
    showAiScope: (rows, title) => showAiScope(rows, title),
    executeSync,
    handleDeleteNode,
  });

  const currentRelations = selectedNode ? (relationsByNodeId[selectedNode.id] || []) : [];
  const definitionForRelation = (relation: { start_node_id: string; end_node_id: string; relation_type: string }) => {
    const source = allNodes.find(node => node.id === relation.start_node_id)?.label || '';
    const target = allNodes.find(node => node.id === relation.end_node_id)?.label || '';
    return relationOptionsFor(source, target).find(definition => definition.code === relation.relation_type);
  };
  const editingRelation = editingRelId ? currentRelations.find(relation => relation.id === editingRelId) : undefined;
  const editingRelationFields = editingRelation ? definitionForRelation(editingRelation)?.properties || [] : [];
  const syncedNodesCount = useMemo(() => {
    return allNodes.filter(n => n.is_synced).length;
  }, [allNodes]);

  const stats = [
    { title: '图谱节点总数', value: allNodes.length, color: '#16A34A', icon: <NodeIndexOutlined /> },
    { title: '平均抽取可信度', value: `${avgNodeCoverage}%`, color: '#10B981', icon: <SafetyCertificateOutlined /> },
    { title: '图谱关系总数', value: relations.length, color: '#6366F1', icon: <ShareAltOutlined /> },
    { title: '已同步业务库', value: syncedNodesCount, color: '#0E7490', icon: <CloudUploadOutlined /> },
    { title: '来源文档', value: docs.length, color: '#8B5CF6', icon: <FileTextOutlined /> },
  ];


  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Page header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 10, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <Typography.Title level={4} style={{ margin: 0 }}>图谱节点实例</Typography.Title>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>图谱节点与关联关系统一维护，支持节点属性与关系审查修改及同步至业务库</Typography.Text>
        </div>
        <Segmented
          value={viewMode}
          onChange={view => {
            const params = new URLSearchParams(searchParams);
            if (view === 'pending') params.set('view', 'pending');
            else params.delete('view');
            setSearchParams(params, { replace: true });
          }}
          options={[
            { value: 'assets', label: '图谱资产' },
            { value: 'pending', label: '待审核' },
          ]}
        />
      </div>

      {viewMode === 'pending' ? (
        <PendingReviewPanel key={linkedDocId} docs={docs} initialDocId={linkedDocId} onChanged={fetchData} />
      ) : (
      <>
      {/* Stats (compact single-line cards so the table keeps the height) */}
      <Row gutter={10} style={{ marginBottom: 10 }}>
        {stats.map(s => (
          <Col style={{ flex: '1 1 0', minWidth: 150 }} key={s.title}>
            <Card size="small" styles={{ body: { padding: '8px 14px' } }}>
              <Statistic
                title={s.title}
                value={s.value}
                prefix={<span style={{ color: s.color }}>{s.icon}</span>}
                valueStyle={{ color: '#0F172A', fontWeight: 600, fontSize: 18 }}
              />
            </Card>
          </Col>
        ))}
      </Row>

      {/* Query Filter Toolbar */}
      <FilterToolbar
        docs={docs}
        inputValues={inputValues}
        setInputValues={setInputValues}
        setQueryFilters={setQueryFilters}
        nodeTypeOptions={nodeTypeOptions}
        selectedGraphNodesCount={selectedGraphNodes.length}
        onBatchAiReview={() => showAiScope(selectedGraphNodes, '勾选的图谱节点')}
        bizSyncing={bizSyncing}
        allNodesCount={allNodes.length}
        handleToolbarSync={handleToolbarSync}
        selectedRowKeysCount={selectedRowKeys.length}
        openMergeModal={openMergeModal}
      />

      {/* Table card */}
      <Card
        style={{ flex: 1, overflow: 'hidden', borderRadius: 12, border: '1px solid #E5E7EB' }}
        styles={{ body: { padding: 0, height: '100%', display: 'flex', flexDirection: 'column' } }}
      >
        {filteredAllNodes.length === 0 && !loading ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="暂无节点数据。在「文档管理」提取图谱后，会出现在这里。"
            style={{ padding: '72px 0' }}
          />
        ) : (
          <Table
            columns={columns}
            dataSource={filteredAllNodes}
            rowKey="id"
            rowSelection={{
              selectedRowKeys,
              onChange: (keys) => setSelectedRowKeys(keys),
            }}
            className="borderless-table fill-table"
            pagination={{ defaultPageSize: 10, showSizeChanger: true, showTotal: total => `共 ${total} 条` }}
            scroll={{ x: 'max-content', y: 1 }}
          />
        )}
      </Card>

      {/* 审查抽屉 */}
      <NodeReviewDrawer
        drawerOpen={drawerOpen}
        setDrawerOpen={setDrawerOpen}
        selectedNode={selectedNode}
        drawerTab={drawerTab}
        setDrawerTab={setDrawerTab}
        diseaseNodeId={diseaseNodeId}
        savingDrawer={savingDrawer}
        handleSaveOnly={handleSaveOnly}
        docMap={docMap}
        drawerForm={drawerForm}
        nodeTypeOptions={nodeTypeOptions}
        openSourceView={openSourceView}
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
        diseaseKnowledge={diseaseKnowledge}
        diseaseKnowledgeError={diseaseKnowledgeError}
      />

      <NodeAiReviewDialog
        scope={aiReviewScope}
        onClose={() => setAiReviewScope(undefined)}
        onOpenSource={(node, source) => {
          if (!node.doc_id) return;
          void openSourceView(node.doc_id, source.chunk_index, source.quote,
            source.page_no ?? undefined, source.section_title ?? undefined);
        }}
      />

      <NewRelationPropertiesModal
        newRelPropertiesOpen={newRelPropertiesOpen}
        setNewRelPropertiesOpen={setNewRelPropertiesOpen}
        newRelPropertiesForm={newRelPropertiesForm}
        newRelForm={newRelForm}
        newRelDefinition={newRelDefinition}
      />

      <EditRelationModal
        editingRelation={editingRelation}
        editingRelationFields={editingRelationFields}
        setEditingRelId={setEditingRelId}
        handleUpdateRelationship={handleUpdateRelationship}
        editRelForm={editRelForm}
        savingRelationship={savingRelationship}
      />

      <SourceViewModal sourceView={sourceView} setSourceView={setSourceView} />

      {/* 业务库同步结果弹窗 */}
      <SyncResultModal bizSyncResult={bizSyncResult} setBizSyncResult={setBizSyncResult} />

      {/* 同病异名节点合并（工具栏入口）：勾选的多个同类型节点并入所选主名称 */}
      <MergeNodesModal
        mergeCandidates={mergeCandidates}
        setMergeCandidates={setMergeCandidates}
        mergeTargetId={mergeTargetId}
        setMergeTargetId={setMergeTargetId}
        mergeAlsoSynonym={mergeAlsoSynonym}
        setMergeAlsoSynonym={setMergeAlsoSynonym}
        handleMergeNodes={handleMergeNodes}
        merging={merging}
      />
      </>
      )}
    </div>
  );
}
