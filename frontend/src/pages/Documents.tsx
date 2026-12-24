import { QueryBar, useQueryDraft } from '../components/QueryBar';
import { DeleteOutlined, ReloadOutlined, UploadOutlined, BuildOutlined, MoreOutlined, PlayCircleOutlined, LinkOutlined, LoadingOutlined, FileSearchOutlined } from '@ant-design/icons';
import { Button, message, Modal, Space, Tag, Tooltip, Typography, Upload, Form, Select, Input, Dropdown, Radio, Alert, Switch } from 'antd';
import type { MenuProps, UploadProps } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useRef, useState, type Key } from 'react';
import { deleteDocument, listDocuments, parseDocument, uploadDocuments, type ParseOptions } from '../api/documents';
import { searchDictTermsForSynonym } from '../api/dictSynonyms';
import { PageHeader } from '../components/PageHeader';
import { SeqTable } from '../components/SeqTable';
import { backfillRuleSources, extractGraph, listExtractJobs, listTemplateGroups, getTemplateGroupReadiness, type GraphTemplateGroup, type PackReadiness } from '../api/knowledge';
import type { DocumentItem } from '../types';

import { DocumentDetails } from '../components/DocumentDetails';
import { dedupeBlockingReasons, extractionBadge, extractionSummary, parseStatus } from '../utils/documentQuality';

function extractionStage(status: string, detail: string | undefined, documentCount: number) {
  if (status === 'running') return '图谱抽取排队中';
  if (status === 'parsing') return '正在准备文档';
  if (detail === 'verifying graph relations') return '正在验证图谱关系';
  if (detail === 'saving graph results') return '正在保存图谱结果';
  if (detail === 'drafting extraction rules') return '正在生成标准和规则草稿';
  if (detail === 'merging documents') return '正在合并文档结果';
  const documents = detail?.match(/^document extraction (\d+\/\d+)$/);
  if (documents && documentCount > 1) return `正在合并抽取 · 已处理 ${documents[1]} 份文档`;
  const entities = detail?.match(/^graph entities (\d+\/\d+)/);
  if (entities) return `正在抽取图谱实体 ${entities[1]}`;
  return documentCount > 1 ? `正在合并抽取 ${documentCount} 份文档` : '正在抽取图谱';
}

// 抽取入口 = 知识整包（疾病/中医…）：包绑定默认模板与字典域，
// 模板下拉为高级覆盖项。旧版「只放行 root=Disease 模板」的硬编码已删除——
// 中医包模板现在同样可抽取。

export function Documents() {
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState('');
  const [parseFilter, setParseFilter] = useState<string>();
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<{ completed: number; total: number } | null>(null);
  const uploadingRef = useRef(false);
  const hasPendingParseRef = useRef(false);
  const refreshSequence = useRef(0);
  const jobsRefreshSequence = useRef(0);
  const activeExtractionNotices = useRef(new Set<string>());
  const [detailDocId, setDetailDocId] = useState<string | null>(null);
  const [detailTab, setDetailTab] = useState('quality');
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

  function finishExtractionNotice(jobId: string, status: 'success' | 'failed', detail?: string | null) {
    if (!activeExtractionNotices.current.delete(jobId)) return;
    const key = `extract_process_${jobId}`;
    if (status === 'failed') {
      message.error({ content: `图谱抽取失败：${detail || '未知错误'}`, key, duration: 8 });
    } else {
      message.success({ content: '图谱抽取已完成，可在「抽取记录」查看结果', key });
    }
  }

  async function refreshJobs() {
    const request = ++jobsRefreshSequence.current;
    try {
      const jobs = await listExtractJobs(50);
      if (request !== jobsRefreshSequence.current) return;
      const nextActive: Record<string, boolean> = {};
      const nextProgress: Record<string, number> = {};
      const nextFailures: Record<string, string> = {};
      const seen = new Set<string>();
      for (const job of jobs) {
        if (job.status === 'success' || job.status === 'failed') {
          finishExtractionNotice(job.id, job.status, job.message);
        }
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
      const listedIds = new Set(jobs.map(job => job.id));
      for (const jobId of activeExtractionNotices.current) {
        if (listedIds.has(jobId)) continue;
        message.destroy(`extract_process_${jobId}`);
        activeExtractionNotices.current.delete(jobId);
      }
      setExtractingDocs(nextActive);
      setJobProgress(nextProgress);
      setJobFailures(nextFailures);
    } catch (e) {
      console.error('加载图谱抽取任务失败', e);
    }
  }

  async function refresh() {
    const request = ++refreshSequence.current;
    setLoading(true);
    try {
      const [documentList] = await Promise.all([listDocuments(), refreshJobs()]);
      if (request === refreshSequence.current) setDocs(documentList);
    } finally {
      if (request === refreshSequence.current) setLoading(false);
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
    hasPendingParseRef.current = docs.some((d) => d.status === 'uploaded' || d.status === 'parsing');
  }, [docs]);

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
          const { job_id, doc_id, doc_ids, status, message: msg, progress } = data;
          if (typeof job_id !== 'string' || job_id.includes(':')) return;
          jobsRefreshSequence.current++;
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
            const stage = extractionStage(status, msg, targetIds.length);
            const suffix = typeof progress === 'number' ? ` · ${progress}%` : '';
            activeExtractionNotices.current.add(job_id);
            message.loading({ content: `${stage}${suffix}`, key: `extract_process_${job_id}` });
          } else if (status === 'success') {
            finishExtractionNotice(job_id, status);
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
            finishExtractionNotice(job_id, status, msg);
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

    // Polling fallback: if the WebSocket drops, keep both extraction jobs
    // and in-flight document parses fresh by reading from the backend.
    const pollTimer = window.setInterval(() => {
      refreshJobs();
      if (hasPendingParseRef.current) {
        listDocuments()
          .then((documentList) => setDocs(documentList))
          .catch(() => {});
      }
    }, 5000);
    
    return () => {
      ws.close();
      window.clearInterval(pollTimer);
      jobsRefreshSequence.current++;
      for (const jobId of activeExtractionNotices.current) {
        message.destroy(`extract_process_${jobId}`);
      }
      activeExtractionNotices.current.clear();
    };
  }, []);

  async function uploadFiles(files: File[]) {
    if (!files.length || uploadingRef.current) return;
    uploadingRef.current = true;
    setUploadProgress({ completed: 0, total: files.length });
    try {
      const { uploaded, failures } = await uploadDocuments(files, (completed) => {
        setUploadProgress({ completed, total: files.length });
      });
      if (failures.length) {
        Modal.warning({
          title: uploaded ? '部分文档上传失败' : '文档上传失败',
          content: (
            <div>
              <p>上传成功 {uploaded} 份，失败 {failures.length} 份。</p>
              <ul style={{ maxHeight: 280, overflowY: 'auto', paddingInlineStart: 20, overflowWrap: 'anywhere' }}>
                {failures.map(({ name, reason }, index) => <li key={index}>{name} · {reason}</li>)}
              </ul>
            </div>
          ),
          okText: '知道了',
        });
      } else if (files.length === 1) {
        message.success('上传成功，已开始后台解析');
      } else {
        message.success(`成功上传 ${uploaded} 份文档，已开始后台解析`);
      }

      if (uploaded) {
        await refresh().catch(() => message.warning('文档已上传，列表刷新失败'));
      }
    } finally {
      uploadingRef.current = false;
      setUploadProgress(null);
    }
  }

  const handleBeforeUpload: NonNullable<UploadProps['beforeUpload']> = (file, files) => {
    // Ant Design 会对同一批中的每个文件调用此回调。
    if (file.uid === files[0]?.uid) void uploadFiles(files);
    return Upload.LIST_IGNORE;
  };

  async function handleParse(docId: string, options?: ParseOptions) {
    setLoading(true);
    try {
      const effectiveOptions: ParseOptions = options ?? { force: true, mode: 'auto' };
      const res = await parseDocument(docId, effectiveOptions);
      const modeHint = effectiveOptions.mode === 'force_ocr'
        ? '（强制 OCR 重扫）'
        : effectiveOptions.mode === 'docling'
          ? '（版面引擎重解析）'
          : '';
      if (res?.status === 'parsing') {
        message.info({ content: `已开始后台重新解析${modeHint}，完成后将自动刷新`, key: `parse_${docId}` });
      } else {
        message.success({ content: '解析完成！', key: `parse_${docId}` });
      }
      await refresh();
    } catch (error: any) {
      message.error({ content: error?.response?.data?.detail || '解析失败', key: `parse_${docId}` });
      await refresh();
    } finally {
      setLoading(false);
    }
  }

  function openDetails(docId: string, tab = 'quality') {
    setDetailDocId(docId);
    setDetailTab(tab);
    setDrawerOpen(true);
  }

  const currentExtractDocs = extractDocs.map(doc => docs.find(item => item.id === doc.id) || doc);
  const blockedExtractDocs = currentExtractDocs.filter(doc =>
    ['parsed', 'indexed', 'indexing'].includes(doc.status) && extractionSummary(doc).blocked);
  const extractionBlocked = blockedExtractDocs.length > 0;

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
    if (currentExtractDocs.length === 0) return;
    if (extractionBlocked) {
      message.warning('部分文档暂不可抽取，请查看原因并修复后再提交');
      return;
    }
    try {
      const values = await form.validateFields();
      const pack = packs.find((p) => p.id === values.pack_id);
      if (!pack?.default_template_id) {
        message.error(`知识包「${pack?.name}」未配置默认抽取模型，请到「模板管理 → 图谱模板 → 配置」中选择`);
        return;
      }
      setLoading(true);

      const unparsedDocs = currentExtractDocs.filter(doc => doc.status !== 'parsed' && doc.status !== 'indexed');
      if (unparsedDocs.length > 0) {
        for (const doc of unparsedDocs) {
          message.loading({ content: `正在自动解析文档：${doc.filename}`, key: 'extract_process' });
          await parseDocument(doc.id);
        }
        message.info({
          content: unparsedDocs.length > 1
            ? `已启动 ${unparsedDocs.length} 份文档后台解析，请等待解析完成后再提交抽取`
            : '已启动后台解析，请等待解析完成后再提交抽取',
          key: 'extract_process',
        });
        await refresh();
        return;
      }

      const docIds = currentExtractDocs.map((doc) => doc.id);
      const focusDiseases = Array.isArray(values.focus_diseases)
        ? values.focus_diseases.map((item: unknown) => String(item || '').trim()).filter(Boolean)
        : [];
      message.loading({ content: '正在提交图谱抽取任务...', key: 'extract_process' });
      await extractGraph({
        doc_ids: docIds,
        pack_id: values.pack_id,
        ...(focusDiseases.length > 0 ? { focus_diseases: focusDiseases } : {}),
      });
      message.success({
        content: focusDiseases.length > 0 ? '病种抽取任务已提交' : `已提交 ${docIds.length} 个独立文档抽取任务`,
        key: 'extract_process',
      });
      setExtractModalOpen(false);
      setSelectedRowKeys([]);
      await refresh();
    } catch (error: unknown) {
      const failKey = 'extract_process';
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

  const search = useQueryDraft({ query, parseFilter }, { query: '', parseFilter: undefined }, next => {
    setQuery(next.query);
    setParseFilter(next.parseFilter);
    setSelectedRowKeys([]);
    setPage(1);
  });
  const keyword = query.trim().toLowerCase();
  const visibleDocs = docs.filter(doc =>
    (!keyword || doc.filename.toLowerCase().includes(keyword)) &&
    (!parseFilter || parseStatus(doc.status).text === parseFilter)
  );

  const columns: ColumnsType<DocumentItem> = [
    { title: '文件名', dataIndex: 'filename', render: (name: string, doc) => (
      <button type="button" className="doc-title clamp-text" title={name} onClick={() => openDetails(doc.id)}>{name}</button>
    ) },
    { title: '解析状态', width: 108, dataIndex: 'status', render: (value) => {
      const status = parseStatus(value);
      return <Tag color={status.color}>{status.text}</Tag>;
    } },
    /*{ title: '可抽状态', width: 136, key: 'extraction_badge', render: (_, record) => {
      const badge = extractionBadge(record);
      if (!badge) return <Typography.Text type="secondary">-</Typography.Text>;
      return (
        <Tooltip title={badge.tooltip}>
          <Tag
            color={badge.color}
            style={{ cursor: 'pointer', marginInlineEnd: 0 }}
            onClick={() => openDetails(record.id, 'quality')}
          >
            {badge.text}
          </Tag>
        </Tooltip>
      );
    } },*/
    { title: '分块数', dataIndex: 'chunk_count', width: 90, render: (v: number, record) => (
        v > 0 ? (
          <Tooltip title="查看切片">
            <Button type="link" size="small" style={{ padding: 0 }} onClick={() => openDetails(record.id, 'chunks')}>
              {v}
            </Button>
          </Tooltip>
        ) : <Typography.Text type="secondary">{v}</Typography.Text>
      ) },
    { title: '更新时间', dataIndex: 'updated_at', width: 190, render: (v) => v ? new Date(v).toLocaleString() : '-' },
    {
      title: '操作',
      width: 248,
      render: (_, record) => {
        const moreItems: MenuProps['items'] = [
          {
            key: 'quality',
            icon: <FileSearchOutlined />,
            label: '解析质量',
            onClick: () => openDetails(record.id)
          },
          {
            key: 'reparse',
            icon: <PlayCircleOutlined />,
            label: '重新解析',
            disabled: record.status === 'parsing',
            onClick: () => handleParse(record.id)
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
          <Space wrap size={4}>
            <Button
              type="link" size="small"
              icon={<BuildOutlined />}
              loading={!!extractingDocs[record.id]}
              onClick={() => openExtractModal(record)}
            >
              {extractingDocs[record.id]
                ? `抽取中${typeof jobProgress[record.id] === 'number' ? ` ${jobProgress[record.id]}%` : ''}`
                : jobFailures[record.id] ? '抽取失败 · 重试' : '图谱抽取'}
            </Button>
            <Button type="link" size="small" icon={<LinkOutlined />} onClick={() => openSourceModal(record)}>
              溯源
            </Button>
            <Dropdown menu={{ items: moreItems }} placement="bottomRight">
              <Button type="text" size="small" aria-label="更多操作" icon={<MoreOutlined />} />
            </Dropdown>
          </Space>
        );
      }
    }
  ];

  return (
    <div className="tpl-main">
      <PageHeader title="文档管理" count={visibleDocs.length}>
        <Space wrap>
          <Button href="/hcm-lab?page=sources">预研 · HCM 补证</Button>
          <Button icon={<ReloadOutlined />} onClick={refresh} loading={loading}>刷新</Button>
          <Upload
            multiple
            accept=".pdf,.docx,.txt,.md,.csv,.json"
            beforeUpload={handleBeforeUpload}
            showUploadList={false}
            disabled={Boolean(uploadProgress)}
          >
            <Button type="primary" icon={<UploadOutlined />} loading={Boolean(uploadProgress)}>
              {uploadProgress ? `上传中（${uploadProgress.completed}/${uploadProgress.total}）` : '上传文档'}
            </Button>
          </Upload>
        </Space>
      </PageHeader>
      <div className="tpl-toolbar">
        <QueryBar {...search.bar}>
          <Input allowClear placeholder="搜索文件名" aria-label="搜索文件名" value={search.draft.query}
            onChange={e => search.update({ query: e.target.value })} style={{ width: 280 }} />
          <Select allowClear placeholder="全部解析状态" aria-label="解析状态" value={search.draft.parseFilter}
            onChange={value => search.update({ parseFilter: value })} style={{ width: 150 }}
            options={['待解析', '解析中', '解析完成', '解析失败'].map(value => ({ value, label: value }))} />
        </QueryBar>
        <Button
          type={selectedRowKeys.length ? 'primary' : 'default'}
          icon={<BuildOutlined />}
          disabled={search.dirty || selectedRowKeys.length === 0}
          onClick={openBulkExtractModal}
        >
          批量图谱抽取（{selectedRowKeys.length}）
        </Button>
      </div>
      <div className="tpl-table-wrap">
        <SeqTable
          rowKey="id"
          tableLayout="fixed"
          size="middle"
          scroll={{ x: 1080 }}
          pagination={{ current: page, onChange: setPage, hideOnSinglePage: true, showTotal: total => `共 ${total} 份` }}
          loading={loading}
          columns={columns}
          dataSource={visibleDocs}
          rowSelection={{ selectedRowKeys, onChange: setSelectedRowKeys }}
        />
      </div>
      
      <DocumentDetails
        document={docs.find(doc => doc.id === detailDocId) || null}
        open={drawerOpen}
        initialTab={detailTab}
        onClose={() => setDrawerOpen(false)}
        onReparse={handleParse}
      />

      <Modal
        title="图谱抽取（按知识包）"
        open={extractModalOpen}
        onOk={handleExtractSubmit}
        onCancel={() => setExtractModalOpen(false)}
        confirmLoading={loading}
        okButtonProps={{ disabled: extractionBlocked || templatesLoading || packs.length === 0 || (!!selectedPackId && !selectedPack?.default_template_id) }}
        okText="开始图谱抽取"
      >
        <div style={{ marginBottom: 16 }}>
          <Typography.Text type="secondary">选择图谱知识模板类型（疾病 / 中医）：结构与字典知识数据都从该类型获取，抽取不再选具体模板。</Typography.Text>
        </div>
        {extractionBlocked && (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 16 }}
            message="部分文档解析质量未通过抽取门禁，暂不可提交"
            description={(
              <ul style={{ paddingLeft: 18, margin: '4px 0 0' }}>
                {blockedExtractDocs.map(doc => {
                  const docReasons = dedupeBlockingReasons(doc);
                  return (
                    <li key={doc.id}>
                      <strong>{doc.filename}</strong>：
                      {docReasons.length > 0 ? docReasons.join('；') : extractionSummary(doc).text}{' '}
                      <Typography.Link onClick={() => { setExtractModalOpen(false); openDetails(doc.id, 'quality'); }}>
                        查看解析质量
                      </Typography.Link>
                    </li>
                  );
                })}
              </ul>
            )}
          />
        )}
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
            extra="选择病种后，仅抽取有原文依据的病种相关内容，并跨所选文档汇总证据。留空时，每份文档独立做开放式抽取。"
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
              placeholder="搜索或输入病种名称、ICD 编码"
              onSearch={(kw) => loadDiseaseOptions(kw)}
              notFoundContent={diseaseSearchLoading ? '搜索疾病字典中...' : '无匹配词条，可直接回车作为自定义病种输入'}
            />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="规则溯源"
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
