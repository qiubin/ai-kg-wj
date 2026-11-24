import { DeleteOutlined, EyeOutlined, ReloadOutlined, UploadOutlined, BuildOutlined, MoreOutlined, PlayCircleOutlined, LinkOutlined, LoadingOutlined } from '@ant-design/icons';
import { Button, Drawer, List, message, Modal, Space, Table, Tag, Tooltip, Typography, Upload, Form, Select, Input, Dropdown, Radio, Alert, Switch } from 'antd';
import type { MenuProps } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useRef, useState, type Key } from 'react';
import { deleteDocument, getChunks, listDocuments, parseDocument, uploadDocument } from '../api/documents';
import { searchDictTermsForSynonym } from '../api/dictSynonyms';
import { backfillRuleSources, extractGraph, listExtractJobs, listTemplateGroups, getTemplateGroupReadiness, type GraphTemplateGroup, type PackReadiness } from '../api/knowledge';
import type { ChunkItem, DocumentItem } from '../types';

const statusColor: Record<string, string> = {
  uploaded: 'blue',
  parsing: 'processing',
  parsed: 'cyan',
  indexing: 'processing',
  indexed: 'green',
  failed: 'red'
};

const statusText: Record<string, string> = {
  uploaded: '已上传',
  parsing: '解析中',
  parsed: '解析完成',
  indexing: '索引中',
  indexed: '已索引',
  failed: '失败'
};

// 抽取入口 = 知识整包（疾病/中医…）：包绑定默认模板与字典域，
// 模板下拉为高级覆盖项。旧版「只放行 root=Disease 模板」的硬编码已删除——
// 中医包模板现在同样可抽取。

export function Documents() {
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [chunks, setChunks] = useState<ChunkItem[]>([]);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [extractingDocs, setExtractingDocs] = useState<Record<string, boolean>>({});
  const [jobProgress, setJobProgress] = useState<Record<string, number>>({});
  const [jobFailures, setJobFailures] = useState<Record<string, string>>({});
  const [selectedRowKeys, setSelectedRowKeys] = useState<Key[]>([]);
  
  // Graph Extraction Modal State
  const [extractModalOpen, setExtractModalOpen] = useState(false);
  const [extractDocs, setExtractDocs] = useState<DocumentItem[]>([]);
  const [packs, setPacks] = useState<GraphTemplateGroup[]>([]);

  const [packReadiness, setPackReadiness] = useState<PackReadiness | null>(null);
  const [templatesLoading, setTemplatesLoading] = useState(true);
  const [diseaseOptions, setDiseaseOptions] = useState<{ value: string; label: string }[]>([]);
  const [diseaseSearchLoading, setDiseaseSearchLoading] = useState(false);
  const diseaseSearchTimerRef = useRef<number | null>(null);
  const [form] = Form.useForm();

  const selectedPackId = Form.useWatch('pack_id', form);
  const selectedPack = packs.find((p) => p.id === selectedPackId);

  function loadDiseaseOptions(keyword = '') {
    if (diseaseSearchTimerRef.current) {
      window.clearTimeout(diseaseSearchTimerRef.current);
    }
    diseaseSearchTimerRef.current = window.setTimeout(async () => {
      setDiseaseSearchLoading(true);
      try {
        const items = await searchDictTermsForSynonym('disease', keyword, 30);
        const seen = new Set<string>();
        const opts: { value: string; label: string }[] = [];
        for (const item of items) {
          const term = (item.term || '').trim();
          const code = (item.code || '').trim();
          if (!term) continue;
          const value = code ? `${term} (${code})` : term;
          if (seen.has(value)) continue;
          seen.add(value);
          opts.push({ value, label: value });
        }
        setDiseaseOptions(opts);
      } catch {
        // 字典尚未导入时静默降级为纯手动输入标签
      } finally {
        setDiseaseSearchLoading(false);
      }
    }, keyword ? 220 : 0);
  }

  useEffect(() => {
    return () => {
      if (diseaseSearchTimerRef.current) {
        window.clearTimeout(diseaseSearchTimerRef.current);
      }
    };
  }, []);

  // 选中包变化：刷新就绪度告警（抽取只按包，模板由包默认决定）。
  useEffect(() => {
    if (!selectedPackId) { setPackReadiness(null); return; }
    getTemplateGroupReadiness(selectedPackId)
      .then(setPackReadiness)
      .catch(() => setPackReadiness(null));
  }, [selectedPackId]);

  // Rule source backfill Modal State
  const [sourceModalOpen, setSourceModalOpen] = useState(false);
  const [sourcingDoc, setSourcingDoc] = useState<DocumentItem | null>(null);
  const [sourceScope, setSourceScope] = useState<'ruleIds' | 'classId'>('ruleIds');
  const [sourceRuleIds, setSourceRuleIds] = useState('');
  const [sourceClassId, setSourceClassId] = useState('');
  const [sourceOverwrite, setSourceOverwrite] = useState(false);
  const [sourcing, setSourcing] = useState(false);
  const [sourceResult, setSourceResult] = useState<any>(null);

  async function refreshJobs() {
    try {
      const jobs = await listExtractJobs(50);
      const nextActive: Record<string, boolean> = {};
      const nextProgress: Record<string, number> = {};
      const nextFailures: Record<string, string> = {};
      const seen = new Set<string>();
      for (const job of jobs) {
        const ids = job.doc_ids?.length ? job.doc_ids : [job.doc_id];
        for (const id of ids) {
          if (seen.has(id)) continue;
          seen.add(id);
          if (job.status === 'running' || job.status === 'parsing' || job.status === 'extracting') {
            nextActive[id] = true;
            if (typeof job.progress === 'number') {
              nextProgress[id] = job.progress;
            }
          } else if (job.status === 'failed') {
            nextFailures[id] = job.message || '图谱抽取失败';
          }
        }
      }
      setExtractingDocs(nextActive);
      setJobProgress(nextProgress);
      setJobFailures(nextFailures);
    } catch (e) {
      console.error('加载图谱抽取任务失败', e);
    }
  }

  async function refresh() {
    setLoading(true);
    try {
      const [documentList] = await Promise.all([listDocuments(), refreshJobs()]);
      setDocs(documentList);
    } finally {
      setLoading(false);
    }
  }

  async function fetchTemplates() {
    setTemplatesLoading(true);
    try {
      const groups = await listTemplateGroups();
      // 纯编辑分组（公共）不进抽取入口；包下拉按种子顺序展示。
      setPacks(groups.filter((g) => g.categories.length > 0 || g.dict_sources.length > 0));
    } catch (e) {
      console.error('加载模板类型失败', e);
      message.error('加载模板类型失败，请刷新后重试');
    } finally {
      setTemplatesLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    fetchTemplates();
    
    // Setup WebSocket for real-time status updates
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    // Using import.meta.env.VITE_API_URL or defaulting to current host for websocket
    const wsUrl = import.meta.env.VITE_API_URL 
      ? import.meta.env.VITE_API_URL.replace(/^http/, 'ws') + '/ws/notifications'
      : `${protocol}//${window.location.host}/api/ws/notifications`;
      
    const ws = new WebSocket(wsUrl);
    
    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type === 'doc_status') {
          // 上传自动解析完成/失败：自动刷新列表，状态无需手动刷新
          const { doc_id, status, message: msg } = data;
          if (status === 'parsed') {
            message.success({ content: msg || '解析完成', key: `parse_${doc_id}` });
          } else if (status === 'failed') {
            message.error({ content: `解析失败：${msg || '未知错误'}`, key: `parse_${doc_id}`, duration: 8 });
          }
          refresh();
        }
        if (data.type === 'extract_status') {
          const { doc_id, doc_ids, status, message: msg, progress } = data;
          const targetIds = Array.isArray(doc_ids) && doc_ids.length ? doc_ids : [doc_id];

          if (status === 'running' || status === 'parsing' || status === 'extracting') {
            setExtractingDocs(prev => {
              const next = { ...prev };
              for (const id of targetIds) next[id] = true;
              return next;
            });
            if (typeof progress === 'number') {
              setJobProgress(prev => {
                const next = { ...prev };
                for (const id of targetIds) next[id] = progress;
                return next;
              });
            }
            setJobFailures(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            const suffix = typeof progress === 'number' ? `（${progress}）` : '';
            const stage = status === 'parsing' ? `文档解析中（首次解析较慢，请耐心等待）${suffix}` : ((msg || 'LLM 图谱抽取中') + suffix);
            const messageKey = `extract_process_${targetIds.join('_')}`;
            message.loading({ content: stage, key: messageKey });
          } else if (status === 'success') {
            message.success({ content: '图谱抽取完成，请到「知识资产库 → 图谱节点实例」查看结果', key: `extract_process_${targetIds.join('_')}` });
            setExtractingDocs(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            setJobProgress(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            setJobFailures(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            refresh();
          } else if (status === 'failed') {
            message.error({ content: `图谱抽取失败：${msg || '未知错误'}`, key: `extract_process_${targetIds.join('_')}`, duration: 8 });
            setExtractingDocs(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            setJobProgress(prev => {
              const next = { ...prev };
              for (const id of targetIds) delete next[id];
              return next;
            });
            setJobFailures(prev => {
              const next = { ...prev };
              for (const id of targetIds) next[id] = msg || '图谱抽取失败';
              return next;
            });
            refresh();
          }
        }
      } catch (e) {
        console.error('WebSocket message parsing error', e);
      }
    };

    // Polling fallback: if the WebSocket drops, keep the extraction status
    // and progress fresh by reading the job list from the backend.
    const pollTimer = window.setInterval(() => {
      refreshJobs();
    }, 15000);
    
    return () => {
      ws.close();
      window.clearInterval(pollTimer);
    };
  }, []);

  async function handleUpload(file: File) {
    setLoading(true);
    try {
      await uploadDocument(file);
      // 上传即落库：文档立即以“解析中”状态出现在列表，解析状态由后台流转，
      // 不阻塞等待解析完成（首次 docling 解析可能较慢）
      message.success('上传成功，已开始后台解析');
      await refresh();
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '上传失败');
      await refresh();
    } finally {
      setLoading(false);
    }
    return false;
  }

  async function handleParse(docId: string) {
    setLoading(true);
    try {
      message.loading({ content: '正在解析文档...', key: 'parse' });
      await parseDocument(docId);
      message.success({ content: '解析完成！', key: 'parse' });
      await refresh();
    } catch (error: any) {
      message.error({ content: error?.response?.data?.detail || '解析失败', key: 'parse' });
      await refresh();
    } finally {
      setLoading(false);
    }
  }

  async function viewChunks(docId: string) {
    setChunks(await getChunks(docId));
    setDrawerOpen(true);
  }

  async function remove(docId: string) {
    Modal.confirm({
      title: '确认删除该文档？',
      content: '会同时删除该文档的切片、向量索引、知识条目、图谱节点与关系。',
      okText: '确认删除',
      okType: 'danger',
      cancelText: '取消',
      onOk: async () => {
        const res = await deleteDocument(docId);
        const c = res?.data?.cascade;
        const detail = c ? `（清理 ${c.deleted_knowledge_items} 知识 / ${c.deleted_kg_nodes} 节点 / ${c.deleted_kg_relationships} 关系 / ${c.deleted_vectors} 向量）` : '';
        message.success(`删除成功 ${detail}`.trim());
        if (c) {
          // 删除传播：Oracle 置失效 + Neo4j 取消同步。任何一步没做完都必须让用户
          // 看见——否则就是"Oracle 里没了、Neo4j 图谱还在"的静默分叉。
          const leftNodes = Number(c.graph_neo_left_nodes || 0);
          const leftRels = Number(c.graph_neo_left_relationships || 0);
          const failed = Number(c.graph_failed || 0);
          const skipped = Number(c.graph_neo_skipped || 0);
          const applied = Number(c.graph_invalidated_nodes || 0) + Number(c.graph_invalidated_relationships || 0);
          if (leftNodes || leftRels || failed || skipped) {
            message.warning({
              content: `图谱同步清理未完全生效：Oracle 置失效 ${applied} 行，Neo4j 残留 ${leftNodes} 节点 / ${leftRels} 关系`
                + `${skipped ? `，跳过 ${skipped}` : ''}${failed ? `，失败 ${failed}` : ''}。`
                + '共享节点或被其它批次占用时会保留，可用 backend/scripts/reconcile_graph_sync.py 复核。',
              duration: 8,
            });
          }
        }
        await refresh();
      }
    });
  }

  // Graph extraction handling
  function openExtractModal(record: DocumentItem) {
    setExtractDocs([record]);
    form.resetFields();
    void fetchTemplates();
    loadDiseaseOptions('');
    setExtractModalOpen(true);
  }

  function openBulkExtractModal() {
    const selectedDocs = docs.filter((doc) => selectedRowKeys.includes(doc.id));
    if (selectedDocs.length === 0) {
      message.warning('请先勾选要做图谱抽取的文档');
      return;
    }
    setExtractDocs(selectedDocs);
    form.resetFields();
    void fetchTemplates();
    loadDiseaseOptions('');
    setExtractModalOpen(true);
  }

  async function handleExtractSubmit() {
    if (extractDocs.length === 0) return;
    try {
      const values = await form.validateFields();
      const pack = packs.find((p) => p.id === values.pack_id);
      if (!pack?.default_template_id) {
        message.error(`知识包「${pack?.name}」未配置默认抽取模型，请到「模板管理 → 图谱模板 → 配置」中选择`);
        return;
      }
      setLoading(true);

      for (const doc of extractDocs) {
        if (doc.status !== 'parsed' && doc.status !== 'indexed') {
          message.loading({ content: `正在自动解析文档：${doc.filename}`, key: 'extract_process' });
          await parseDocument(doc.id);
        }
      }

      const docIds = extractDocs.map((doc) => doc.id);
      const focusDiseases = Array.isArray(values.focus_diseases)
        ? values.focus_diseases.map((item: unknown) => String(item || '').trim()).filter(Boolean)
        : [];
      message.loading({ content: '正在提交图谱抽取任务...', key: 'extract_process' });
      await extractGraph({
        doc_ids: docIds,
        pack_id: values.pack_id,
        ...(focusDiseases.length > 0 ? { focus_diseases: focusDiseases } : {}),
      });
      message.success({ content: '图谱抽取任务已提交（后台执行），完成后自动提示', key: `extract_process_${docIds.join('_')}` });
      setExtractModalOpen(false);
      setSelectedRowKeys([]);
      await refresh();
    } catch (error: unknown) {
      const failKey = `extract_process_${extractDocs.map((d) => d.id).join('_')}`;
      let detail = '图谱抽取失败';
      if (error && typeof error === 'object' && 'response' in error) {
        const resp = error.response;
        if (resp && typeof resp === 'object' && 'data' in resp) {
          const data = resp.data;
          if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string' && data.detail) {
            detail = data.detail;
          }
        }
      }
      message.error({ content: detail, key: failKey });
    } finally {
      setLoading(false);
    }
  }
  // Rule source backfill handling
  function openSourceModal(record: DocumentItem) {
    setSourcingDoc(record);
    setSourceScope('ruleIds');
    setSourceRuleIds('');
    setSourceClassId('');
    setSourceOverwrite(false);
    setSourceResult(null);
    setSourceModalOpen(true);
  }

  async function handleSourceSubmit() {
    if (!sourcingDoc) return;
    const ruleIds = sourceScope === 'ruleIds'
      ? sourceRuleIds.split(/[，,、\s]+/).map(s => s.trim()).filter(Boolean)
      : [];
    const classId = sourceScope === 'classId' ? sourceClassId.trim() : '';
    if (sourceScope === 'ruleIds' && ruleIds.length === 0) {
      message.error('请输入至少一个规则 ID');
      return;
    }
    if (sourceScope === 'classId' && !classId) {
      message.error('请输入 CLASS_ID');
      return;
    }
    setSourcing(true);
    try {
      message.loading({ content: '正在提取并回填规则出处（LLM 解析中）...', key: 'source_process' });
      const res = await backfillRuleSources({
        doc_id: sourcingDoc.id,
        rule_ids: ruleIds.length > 0 ? ruleIds : undefined,
        class_id: classId || undefined,
        overwrite: sourceOverwrite,
      });
      setSourceResult(res);
      message.success({ content: res.message || '溯源完成', key: 'source_process' });
    } catch (error: any) {
      message.error({ content: error?.response?.data?.detail || '溯源失败', key: 'source_process' });
    } finally {
      setSourcing(false);
    }
  }

  const columns: ColumnsType<DocumentItem> = [
    { title: '文件名', dataIndex: 'filename' },
    { title: '状态', dataIndex: 'status', render: (v, record) => {
        const progress = jobProgress[record.id];
        if (extractingDocs[record.id]) {
          return (
            <Tag color="processing" icon={<LoadingOutlined />}>
              图谱抽取中{typeof progress === 'number' ? ` ${progress}%` : ''}
            </Tag>
          );
        }
        const failure = jobFailures[record.id];
        if (failure) {
          return <Tooltip title={failure}><Tag color="error">图谱抽取失败</Tag></Tooltip>;
        }
        if (record.dropped_pages?.length) {
          return (
            <Tooltip title={`解析时缺 ${record.dropped_pages.length} 页（第 ${record.dropped_pages.join('、')} 页），内容不完整，抽取结果可能缺失`}>
              <Tag color="warning">已解析·缺页 {record.dropped_pages.length}</Tag>
            </Tooltip>
          );
        }
        return <Tag color={statusColor[v] || 'default'}>{statusText[v] || v}</Tag>;
      } },
    { title: '分块数', dataIndex: 'chunk_count', width: 90 },
    { title: '更新时间', dataIndex: 'updated_at', width: 190, render: (v) => v ? new Date(v).toLocaleString() : '-' },
    {
      title: '操作',
      width: 200,
      render: (_, record) => {
        const moreItems: MenuProps['items'] = [
          {
            key: 'view',
            icon: <EyeOutlined />,
            label: '查看切片',
            onClick: () => viewChunks(record.id)
          },
          {
            key: 'delete',
            icon: <DeleteOutlined />,
            label: '删除',
            danger: true,
            onClick: () => remove(record.id)
          }
        ];

        return (
          <Space>
            {/* 隐藏单独的解析按钮 
            <Button
              icon={<PlayCircleOutlined />}
              onClick={() => handleParse(record.id)}
            >
              解析
            </Button>
            */}
            <Button
              type="primary"
              style={{ background: '#722ed1', borderColor: '#722ed1' }}
              icon={<BuildOutlined />}
              onClick={() => openExtractModal(record)}
            >
              ✨ 图谱抽取
            </Button>
            <Button icon={<LinkOutlined />} onClick={() => openSourceModal(record)}>
              溯源
            </Button>
            <Dropdown menu={{ items: moreItems }} placement="bottomRight">
              <Button type="text" icon={<MoreOutlined />} />
            </Dropdown>
          </Space>
        );
      }
    }
  ];

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Upload beforeUpload={handleUpload} showUploadList={false}>
          <Button icon={<UploadOutlined />}>上传文档</Button>
        </Upload>
        <Button icon={<ReloadOutlined />} onClick={refresh}>刷新</Button>
        <Button
          type="primary"
          icon={<BuildOutlined />}
          disabled={selectedRowKeys.length === 0}
          onClick={openBulkExtractModal}
        >
          批量图谱抽取（{selectedRowKeys.length}）
        </Button>
      </Space>
      <Table
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={docs}
        rowSelection={{ selectedRowKeys, onChange: (keys) => setSelectedRowKeys(keys) }}
      />
      
      <Drawer title="文档切片查看" width={760} open={drawerOpen} onClose={() => setDrawerOpen(false)}>
        <List
          dataSource={chunks}
          renderItem={(item) => (
            <List.Item>
              <div>
                <Typography.Text type="secondary">
                  #{item.chunk_index} {item.section_title ? `｜${item.section_title}` : ''} {item.page_no ? `｜第 ${item.page_no} 页` : ''}
                </Typography.Text>
                <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8 }}>{item.content}</Typography.Paragraph>
              </div>
            </List.Item>
          )}
        />
      </Drawer>

      <Modal
        title="✨ 图谱抽取（按知识包）"
        open={extractModalOpen}
        onOk={handleExtractSubmit}
        onCancel={() => setExtractModalOpen(false)}
        confirmLoading={loading}
        okButtonProps={{ disabled: templatesLoading || packs.length === 0 || (!!selectedPackId && !selectedPack?.default_template_id) }}
        okText="开始图谱抽取"
      >
        <div style={{ marginBottom: 16 }}>
          <Typography.Text type="secondary">选择图谱知识模板类型（疾病 / 中医）：结构与字典知识数据都从该类型获取，抽取不再选具体模板。</Typography.Text>
        </div>
        {!templatesLoading && packs.length === 0 && (
          <Alert type="warning" showIcon message="暂无模板类型，请先到模板管理配置（类型 + 默认模板）。" style={{ marginBottom: 16 }} />
        )}
        {packReadiness && packReadiness.sources.some((s) => !s.imported) && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="部分字典源未导入"
            description={<>抽取照常执行，但相关节点会因挂不上码整批 pending。<br />未导入：{packReadiness.sources.filter((s) => !s.imported).map((s) => s.label).join('、')}（模板页 → 类型 → 字典数据 可导入）</>}
          />
        )}
        <div style={{ marginBottom: 24 }}>
          <Typography.Text type="secondary">当前目标文档：</Typography.Text>
          <Typography.Text strong style={{ marginLeft: 8 }}>{extractDocs.length === 1 ? extractDocs[0].filename : `${extractDocs.length} 个文档`}</Typography.Text>
        </div>
        <Form form={form} layout="vertical">
          <Form.Item
            name="pack_id"
            label="知识模板"
            rules={[{ required: true, message: '请选择模板类型' }]}
          >
            <Select placeholder="请选择模板类型" loading={templatesLoading}>
              {packs.map((p) => <Select.Option key={p.id} value={p.id}>{p.name}</Select.Option>)}
            </Select>
          </Form.Item>
          {selectedPack && !selectedPack.default_template_id && (
            <Alert
              type="error"
              showIcon
              message="该知识包未配置默认抽取模型"
              description="请到「模板管理 → 图谱模板 → 配置」中指定默认抽取入口模型后再来抽取。"
            />
          )}
          <Form.Item
            name="focus_diseases"
            label="目标病种（可选）"
            extra="默认留空按全文开放式抽取；指定后将聚焦目标病种及其亚型抽取，并在抽完后按病种跨文档汇总起草规则（支持从疾病字典搜索或直接输入多个病种名/ICD编码）。"
            style={{ marginTop: 12, marginBottom: 0 }}
          >
            <Select
              mode="tags"
              allowClear
              showSearch
              filterOption={false}
              loading={diseaseSearchLoading}
              options={diseaseOptions}
              tokenSeparators={[',', '，', ';', '；', '、']}
              placeholder="留空=全篇开放抽取；或搜索/输入如：急性心肌梗死、STEMI"
              onSearch={(kw) => loadDiseaseOptions(kw)}
              notFoundContent={diseaseSearchLoading ? '搜索疾病字典中...' : '无匹配词条，可直接回车作为自定义病种输入'}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="🔗 规则溯源"
        open={sourceModalOpen}
        onOk={handleSourceSubmit}
        onCancel={() => setSourceModalOpen(false)}
        confirmLoading={sourcing}
        okText="开始溯源"
        width={640}
      >
        <div style={{ marginBottom: 16 }}>
          <Typography.Text type="secondary">目标文档：</Typography.Text>
          <Typography.Text strong style={{ marginLeft: 8 }}>{sourcingDoc?.filename}</Typography.Text>
        </div>
        <div style={{ marginBottom: 8 }}>
          <Radio.Group value={sourceScope} onChange={e => setSourceScope(e.target.value)}>
            <Radio.Button value="ruleIds">按规则 ID 数组</Radio.Button>
            <Radio.Button value="classId">按疾病分类 CLASS_ID</Radio.Button>
          </Radio.Group>
        </div>
        {sourceScope === 'ruleIds' ? (
          <Input.TextArea
            rows={3}
            placeholder="输入规则 ID，多个用逗号分隔。例如：1e36ce4ebc37d976338693ec6f70dabc, 1274be6f742340c9cb9756d300e0d763"
            value={sourceRuleIds}
            onChange={e => setSourceRuleIds(e.target.value)}
          />
        ) : (
          <Input
            placeholder="输入 CLASS_ID，该分类下所有规则（VALID_FLAG=1）将参与溯源"
            value={sourceClassId}
            onChange={e => setSourceClassId(e.target.value)}
          />
        )}
        <div style={{ marginTop: 12, display: 'flex', alignItems: 'center', gap: 8 }}>
          <Switch
            checked={sourceOverwrite}
            onChange={setSourceOverwrite}
            size="small"
          />
          <Typography.Text style={{ fontSize: 13 }}>
            覆盖已有出处字段（开启后将用本次溯源提取结果覆盖已有字段）
          </Typography.Text>
        </div>
        <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0, fontSize: 12 }}>
          以规则及其明细（r_rules_detail.content，规则条件原文）作为提示词锚点，从本文档提取 sourceName / publishTime / sourceText（sourceUrl 取文档存储路径）。{sourceOverwrite ? '当前为【覆盖模式】：提取匹配成功后将强制更新已有字段。' : '当前为【保护模式】：已有值的字段予以保留，仅补全缺失字段。'}
        </Typography.Paragraph>
        {sourceResult && (
          <Alert
            style={{ marginTop: 16 }}
            type={sourceResult.updated > 0 ? 'success' : 'info'}
            showIcon
            message="溯源结果"
            description={
              <div>
                <div>范围内规则：{sourceResult.total} 条 ｜ 已回填：{sourceResult.updated} 条 ｜ 已齐全跳过：{sourceResult.skipped} 条</div>
                <div>补充字段：sourceName {sourceResult.field_counts?.sourceName ?? 0} ｜ publishTime {sourceResult.field_counts?.publishTime ?? 0} ｜ sourceText {sourceResult.field_counts?.sourceText ?? 0} ｜ sourceUrl {sourceResult.field_counts?.sourceUrl ?? 0}</div>
                {sourceResult.failed?.length > 0 && (
                  <div style={{ marginTop: 8, maxHeight: 120, overflowY: 'auto' }}>
                    {sourceResult.failed.map((f: any, i: number) => (
                      <div key={i} style={{ fontSize: 12 }}>
                        <Typography.Text type="danger">[失败] {f.rule_id}</Typography.Text>：{f.reason}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            }
          />
        )}
      </Modal>
    </div>
  );
}
