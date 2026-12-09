import { Alert, Button, Drawer, Dropdown, Form, Input, Modal, Select, Space, Tag, Typography, message } from 'antd';
import type { MenuProps } from 'antd';
import { SeqTable } from '../../components/SeqTable';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../../api/client';
import { listDocuments } from '../../api/documents';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';

type Term = { id: string; business_id: string; code: string; term: string; metadata?: {
  contexts?: { sample_id: string; method: string; unit: string }[];
} };
type Candidate = {
  id: string; raw: string; category: string; category_label: string; kind: string; scope: string;
  options: Term[]; source_count: number; review_status: string; publish_status: string;
  reviewed_by: string; error: string; decision: Partial<Review>;
  result: { code?: string; business_id?: string; updated_nodes?: number; conflicts?: string[] };
};
type Evidence = { doc_id: string; title: string; page_no: number; section: string; quote: string };
type Review = { action: string; reviewer: string; target_id?: string; target_code?: string; target?: string;
  name?: string; new_code?: string; class_id?: string; term_code_rule?: string; note?: string };
type Proposal = { doc_id: string; category: string; raw: string; quote: string };
type BatchResult = { results: { id: string; ok: boolean; error?: string }[]; ok: number; failed: number };
type BatchOutcome = { title: string; rows: { raw: string; error: string }[] };
// 批量审核只放不需要逐条指定目标的动作；create_local 的正式编码在弹窗里逐条填
const batchActions = ['maintenance', 'reject', 'alias_local', 'create_local'];
const REVIEW_BATCH_LIMIT = 200;
const PUBLISH_BATCH_LIMIT = 50;

const kindLabels: Record<string, string> = { bind: '待绑定', alias: '新别名', missing: '疑似缺词', ambiguous: '编码冲突' };
const publishLabels: Record<string, string> = {
  none: '未发布', queued: '待发布', publishing: '发布中', published: '已发布', failed: '发布失败', maintenance: '待业务维护',
};
const reviewLabels: Record<string, string> = { pending: '待审核', approved: '已通过', rejected: '已驳回', resolved: '无需审核' };
const reviewActions = [
  { value: 'bind', label: '匹配已有词条' }, { value: 'alias_local', label: '发布为本地同义词' },
  { value: 'alias_business', label: '发布为业务同义词' }, { value: 'create_business', label: '新增业务词条' },
  { value: 'create_local', label: '新增本地检查所见' }, { value: 'maintenance', label: '交由业务维护' },
  { value: 'resolve_business', label: '确认业务侧已维护' }, { value: 'reject', label: '驳回' },
];
const allowCreate = ['clinical_term', 'term_class', 'lab_sample'];
const targets = ['bind', 'alias_local', 'alias_business', 'resolve_business'];

function errorText(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : '操作失败，请刷新后重试';
}

function TermSelect({ category, suggestions, value, onChange, idOnly = false }: {
  category: string; suggestions?: Term[]; idOnly?: boolean; value?: string; onChange?: (value: string) => void;
}) {
  const [keyword, setKeyword] = useState('');
  const [rows, setRows] = useState<Term[]>([]);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setLoading(true);
      api.get<{ items: Term[] }>('/dict/terms', {
        params: { category, q: keyword, limit: 60 }, signal: controller.signal,
      }).then(({ data }) => setRows(data.items)).catch((error) => {
        if (!controller.signal.aborted) void message.error(errorText(error));
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 200);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [category, keyword]);
  const unique = new Map<string, Term>();
  for (const term of [...rows, ...(suggestions ?? [])]) {
    if (term.business_id || term.code) unique.set(term.business_id ? `id:${term.business_id}` : `code:${term.code}`, term);
  }
  return <Select showSearch filterOption={false} onSearch={setKeyword} loading={loading} value={value} onChange={onChange}
    placeholder="按名称或编码搜索" options={[...unique.entries()].map(([key, term]) => ({
      value: idOnly ? term.business_id : key,
      label: [term.term, term.code, !idOnly && term.business_id, ...new Set(
        (term.metadata?.contexts ?? []).map(({ method, unit }) => [method, unit].filter(Boolean).join(' ')),
      )].filter(Boolean).join(' · '),
    }))} />;
}

export function DictCandidateReview() {
  const [search, setSearch] = useSearchParams();
  const docId = search.get('doc_id') ?? '';
  const jobId = search.get('job_id') ?? '';
  const [items, setItems] = useState<Candidate[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState(jobId ? '' : 'pending');
  const [category, setCategory] = useState('');
  const [keyword, setKeyword] = useState('');
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState<Candidate>();
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [proposing, setProposing] = useState(false);
  const [documents, setDocuments] = useState<{ value: string; label: string }[]>([]);
  const [form] = Form.useForm<Review>();
  const [proposalForm] = Form.useForm<Proposal>();
  const [codeForm] = Form.useForm<{ codes: { code?: string }[] }>();
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [batchAction, setBatchAction] = useState('');
  const [batchTarget, setBatchTarget] = useState<string>();
  const [batchNote, setBatchNote] = useState('');
  const [coding, setCoding] = useState(false);
  const [batchResult, setBatchResult] = useState<BatchOutcome>();
  // 跨页保留选中项：记住翻过的候选，批量结果里按 id 取名称
  const seen = useRef(new Map<string, Candidate>());
  const action = Form.useWatch('action', form);
  const pageSize = DEFAULT_TABLE_PAGE_SIZE;

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const { data } = await api.get<{ total: number; items: Candidate[] }>('/dict/candidates', {
        params: { category, status, doc_id: docId, job_id: jobId, q: keyword, limit: pageSize, offset: (page - 1) * pageSize },
        signal,
      });
      setTotal(data.total);
      setItems(data.items);
      data.items.forEach((item) => seen.current.set(item.id, item));
    } catch (error) {
      if (!signal?.aborted) void message.error(errorText(error));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [category, docId, jobId, keyword, page, status]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    api.get<{ category_labels: Record<string, string> }>('/dict/status')
      .then(({ data }) => setCategories(data.category_labels)).catch((error) => void message.error(errorText(error)));
  }, []);

  const activeId = active?.id;
  useEffect(() => {
    if (!activeId) return;
    const controller = new AbortController();
    api.get<{ items: Evidence[] }>(`/dict/candidates/${activeId}/sources`, { signal: controller.signal })
      .then(({ data }) => setEvidence(data.items)).catch((error) => {
        if (!controller.signal.aborted) void message.error(errorText(error));
      });
    return () => controller.abort();
  }, [activeId]);

  function open(item: Candidate) {
    setEvidence([]);
    setActive(item);
    form.resetFields();
    const first = item.options.length === 1 ? item.options[0] : undefined;
    const selectedId = item.decision.target_id || first?.business_id;
    const selectedCode = item.decision.target_code || first?.code;
    form.setFieldsValue({
      ...item.decision, name: item.decision.name || item.raw, reviewer: item.reviewed_by,
      target: selectedId ? `id:${selectedId}` : selectedCode ? `code:${selectedCode}` : undefined,
      action: item.publish_status === 'maintenance' ? 'resolve_business' : item.decision.action ||
        (item.kind === 'alias' ? 'alias_local' : item.kind === 'missing' ? 'maintenance' : 'bind'),
    });
  }

  async function save(publish: boolean, retry = false) {
    if (!active || busy) return;
    let values: Review | undefined;
    if (!retry) {
      try { values = await form.validateFields(); } catch { return; }
    }
    setBusy(true);
    try {
      let item = active;
      if (values) {
        const { target, ...decision } = values;
        const { data } = await api.post<Candidate>(`/dict/candidates/${active.id}/review`, {
          ...decision, target_id: target?.startsWith('id:') ? target.slice(3) : '',
          target_code: target?.startsWith('code:') ? target.slice(5) : '',
        });
        item = data;
        setActive(item);
      }
      if (publish && ['queued', 'failed', 'publishing'].includes(item.publish_status)) {
        const { data } = await api.post<Candidate>(`/dict/candidates/${item.id}/publish`);
        item = data;
        setActive(item);
      }
      if (item.publish_status === 'failed') void message.error(item.error || '发布失败');
      else void message.success(item.publish_status === 'published' ? '发布成功' : '审核已保存');
      await load();
    } catch (error) {
      void message.error(errorText(error));
    } finally { setBusy(false); }
  }

  async function backfill() {
    setBusy(true);
    try {
      let cursor = '';
      let count = 0;
      do {
        const response: { data: { documents: number; next: string } } = await api.post('/dict/candidates/backfill', null, {
          params: { doc_id: docId, after: cursor },
        });
        count += response.data.documents;
        cursor = response.data.next;
      } while (cursor);
      void message.success(`已扫描 ${count} 份文档`);
      await load();
    } catch (error) { void message.error(errorText(error)); }
    finally { setBusy(false); }
  }

  async function openProposal() {
    proposalForm.resetFields();
    proposalForm.setFieldsValue({ doc_id: docId || undefined, category: category || undefined });
    setProposing(true);
    try {
      const docs = await listDocuments();
      setDocuments(docs.map((doc) => ({ value: doc.id, label: doc.title })));
    } catch (error) { void message.error(errorText(error)); }
  }

  async function submitProposal() {
    let proposal: Proposal;
    try { proposal = await proposalForm.validateFields(); } catch { return; }
    setBusy(true);
    try {
      await api.post('/dict/candidates', proposal);
      setProposing(false);
      setSearch({});
      setCategory('');
      setStatus('pending');
      setPage(1);
      await load();
      void message.success('已提交字典候选');
    } catch (error) { void message.error(errorText(error)); }
    finally { setBusy(false); }
  }

  const selected = selectedKeys.flatMap((id) => { const item = seen.current.get(id); return item ? [item] : []; });
  const selectedCategories = new Set(selected.map((item) => item.category));
  // 批量动作的置灰原因：不满足时下拉项置灰，并在操作条上说明
  const batchLimits: Record<string, string> = {};
  if (selectedCategories.size !== 1) batchLimits.alias_local = '所选候选需属于同一字典，才能共用一个标准词条';
  else if (selected.some((item) => item.category === 'term_class')) batchLimits.alias_local = '术语分类不支持发布为本地同义词';
  if (selected.some((item) => item.category !== 'exam_basis')) batchLimits.create_local = '仅检查所见类候选可用';
  const batchLabel = (action: string) => reviewActions.find((item) => item.value === action)?.label ?? action;
  const batchMenu: MenuProps['items'] = batchActions.map((value) => ({
    key: value, label: batchLabel(value), disabled: Boolean(batchLimits[value]),
  }));
  const batchHints = batchActions.filter((value) => batchLimits[value]).map((value) => `${batchLabel(value)}：${batchLimits[value]}`);
  const reviewTooMany = selectedKeys.length > REVIEW_BATCH_LIMIT;
  const publishTooMany = selectedKeys.length > PUBLISH_BATCH_LIMIT;

  async function pickBatch(action: string) {
    if (batchLimits[action]) return;
    // 批量审核沿用抽屉里的审核人字段和必填校验
    try { await form.validateFields(['reviewer']); } catch { return; }
    if (action === 'create_local') {
      codeForm.setFieldsValue({ codes: selected.map(() => ({ code: '' })) });
      setCoding(true);
      return;
    }
    setBatchTarget(undefined);
    setBatchNote('');
    setBatchAction(action);
  }

  function confirmBatch() {
    Modal.confirm({
      title: `批量${batchLabel(batchAction)}`, okText: '确认执行', okButtonProps: { danger: batchAction === 'reject' },
      content: `将作用于 ${selectedKeys.length} 条候选，确认执行？`,
      onOk: () => runBatchReview(batchAction, batchTarget, batchNote, batchLabel(batchAction)),
    });
  }

  function confirmPublish() {
    const approved = selected.filter((item) => item.review_status === 'approved').length;
    Modal.confirm({
      title: '批量发布', okText: '确认发布',
      content: `将作用于 ${selectedKeys.length} 条候选：已审核通过的 ${approved} 条会被发布，其余标为失败。确认执行？`,
      onOk: runBatchPublish,
    });
  }

  async function runBatchReview(action: string, target: string | undefined, note: string, label: string, codes?: Record<string, string>) {
    setBusy(true);
    try {
      const { data } = await api.post<BatchResult>('/dict/candidates/review-batch', {
        ids: selectedKeys, action, reviewer: String(form.getFieldValue('reviewer') ?? '').trim(), note,
        target_id: target?.startsWith('id:') ? target.slice(3) : '',
        target_code: target?.startsWith('code:') ? target.slice(5) : '',
        ...(codes ? { codes } : {}),
      });
      await reportBatch(label, data);
    } catch (error) { void message.error(errorText(error)); }
    finally { setBusy(false); }
  }

  async function submitCodes() {
    let values: { codes: { code?: string }[] };
    try { values = await codeForm.validateFields(); } catch { return; }
    const codes: Record<string, string> = {};
    selected.forEach((item, index) => {
      const code = values.codes[index]?.code?.trim();
      if (code) codes[item.id] = code;
    });
    setCoding(false);
    await runBatchReview('create_local', undefined, '', batchLabel('create_local'), codes);
  }

  async function runBatchPublish() {
    setBusy(true);
    try {
      const { data } = await api.post<BatchResult>('/dict/candidates/publish-batch', { ids: selectedKeys });
      await reportBatch('发布', data);
    } catch (error) { void message.error(errorText(error)); }
    finally { setBusy(false); }
  }

  async function reportBatch(label: string, data: BatchResult) {
    // 批量操作后刷新列表并清空选择；失败的逐条列出名称和原因
    setBatchAction('');
    setSelectedKeys([]);
    await load();
    if (!data.failed) { void message.success(`批量${label}完成：成功 ${data.ok} 条`); return; }
    setBatchResult({
      title: `批量${label}完成：成功 ${data.ok} 条，失败 ${data.failed} 条`,
      rows: data.results.filter((item) => !item.ok).map((item) => ({
        raw: seen.current.get(item.id)?.raw ?? item.id, error: item.error ?? '',
      })),
    });
  }

  const locked = active && (active.review_status === 'resolved' || ['publishing', 'published', 'failed'].includes(active.publish_status));
  return <div className="tpl-main">
    <div className="tpl-main-header">
      <h2 className="tpl-main-title">字典补充审核</h2>
      <Space wrap>
        <Button loading={busy} disabled={Boolean(jobId)} onClick={() => void backfill()}>扫描历史结果</Button>
        <Button type="primary" onClick={() => void openProposal()}>提交候选</Button>
      </Space>
    </div>
    <Space wrap className="tpl-toolbar">
      <Input.Search placeholder="搜索原词" allowClear onSearch={(value) => { setKeyword(value); setPage(1); }} />
      <Select showSearch={SEARCHABLE_SELECT} style={{ width: 145 }} value={status} onChange={(value) => { setStatus(value); setPage(1); }} options={[
        { value: '', label: '全部审核状态' }, ...Object.entries(reviewLabels).map(([value, label]) => ({ value, label })),
      ]} />
      <Select showSearch={SEARCHABLE_SELECT} style={{ width: 185 }} value={category} onChange={(value) => { setCategory(value); setPage(1); }} options={[
        { value: '', label: '全部字典' }, ...Object.entries(categories).map(([value, label]) => ({ value, label })),
      ]} />
      {(jobId || docId) && <Tag closable onClose={() => { setSearch({}); setPage(1); }}>按抽取记录筛选</Tag>}
    </Space>
    {selectedKeys.length > 0 && <Space wrap style={{ marginBottom: 12 }}>
      <Typography.Text>已选 {selectedKeys.length} 条</Typography.Text>
      <Button type="link" size="small" onClick={() => setSelectedKeys([])}>清空选择</Button>
      <Form form={form} layout="inline">
        <Form.Item name="reviewer" label="审核人" rules={[{ required: true, whitespace: true }]} style={{ marginBottom: 0 }}>
          <Input maxLength={80} style={{ width: 140 }} />
        </Form.Item>
      </Form>
      <Dropdown menu={{ items: batchMenu, onClick: ({ key }) => void pickBatch(key) }}>
        <Button disabled={busy || reviewTooMany}>批量审核</Button>
      </Dropdown>
      <Button disabled={busy || publishTooMany} onClick={confirmPublish}>批量发布</Button>
      {reviewTooMany && <Typography.Text type="warning">一次最多审核 {REVIEW_BATCH_LIMIT} 条，请减少选择</Typography.Text>}
      {publishTooMany && <Typography.Text type="warning">一次最多发布 {PUBLISH_BATCH_LIMIT} 条，请减少选择</Typography.Text>}
      {!reviewTooMany && batchHints.length > 0 && <Typography.Text type="secondary">不可用：{batchHints.join('；')}</Typography.Text>}
    </Space>}
    {batchAction && selectedKeys.length > 0 && <Space wrap style={{ marginBottom: 12 }}>
      <Typography.Text strong>批量{batchLabel(batchAction)}</Typography.Text>
      {batchAction === 'alias_local' && <span style={{ display: 'inline-block', width: 280 }}>
        <TermSelect key={selected[0].category} category={selected[0].category} value={batchTarget} onChange={setBatchTarget} />
      </span>}
      <Input placeholder="审核意见（选填）" maxLength={500} value={batchNote}
        onChange={(event) => setBatchNote(event.target.value)} style={{ width: 240 }} />
      <Typography.Text type="secondary">将作用于 {selectedKeys.length} 条候选</Typography.Text>
      <Button type="primary" disabled={batchAction === 'alias_local' && !batchTarget} onClick={confirmBatch}>下一步</Button>
      <Button onClick={() => setBatchAction('')}>取消</Button>
    </Space>}
    <SeqTable<Candidate> rowKey="id" size="middle" loading={loading} dataSource={items} rowSelection={{
      selectedRowKeys: selectedKeys, preserveSelectedRowKeys: true,
      onChange: (keys, rows) => { rows.forEach((item) => seen.current.set(item.id, item)); setSelectedKeys(keys.map(String)); },
    }} pagination={{
      current: page, pageSize, total, showSizeChanger: false, onChange: setPage,
    }} columns={[
      { title: '原词', dataIndex: 'raw' }, { title: '目标字典', dataIndex: 'category_label' },
      { title: '候选类型', render: (_, item) => item.review_status === 'resolved' ? '已匹配标准词' : kindLabels[item.kind] || item.kind },
      { title: '原文出处', dataIndex: 'source_count' },
      { title: '审核', render: (_, item) => reviewLabels[item.review_status] || item.review_status },
      { title: '发布', render: (_, item) => <Tag color={item.publish_status === 'failed' ? 'error' : item.publish_status === 'published' ? 'success' : undefined}>
        {publishLabels[item.publish_status] || item.publish_status}</Tag> },
      { title: '操作', render: (_, item) => <Button type="link" onClick={() => open(item)}>查看</Button> },
    ]} />
    <Modal title="提交字典候选" open={proposing} okText="提交" confirmLoading={busy}
      onCancel={() => setProposing(false)} onOk={() => void submitProposal()}>
      <Form form={proposalForm} layout="vertical">
        <Form.Item name="doc_id" label="来源文档" rules={[{ required: true }]}>
          <Select showSearch optionFilterProp="label" options={documents} />
        </Form.Item>
        <Form.Item name="category" label="目标字典" rules={[{ required: true }]}>
          <Select options={Object.entries(categories).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
        <Form.Item name="raw" label="原词" rules={[{ required: true, min: 2 }]}><Input maxLength={160} /></Form.Item>
        <Form.Item name="quote" label="包含原词的原文" rules={[{ required: true }]}><Input.TextArea maxLength={1200} /></Form.Item>
      </Form>
    </Modal>
    <Drawer title={active?.raw} open={Boolean(active)} onClose={() => setActive(undefined)} width="min(720px, 100vw)"
      extra={active && <Space>
        {!locked && <Button loading={busy} onClick={() => void save(false)}>保存审核</Button>}
        {!locked && <Button type="primary" loading={busy} onClick={() => void save(true)}>通过并发布</Button>}
        {['queued', 'failed', 'publishing'].includes(active.publish_status) &&
          <Button loading={busy} onClick={() => void save(true, true)}>{active.publish_status === 'queued' ? '发布已审核结果' : '重试发布'}</Button>}
      </Space>}>
      {active && <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Space wrap><Tag>{active.category_label}</Tag><Tag>{active.review_status === 'resolved' ? '已匹配标准词' : kindLabels[active.kind]}</Tag><Tag>{publishLabels[active.publish_status]}</Tag></Space>
        {active.review_status === 'resolved' && <Alert type="success" showIcon title={active.decision.note} />}
        {active.error && <Alert type="error" showIcon title={active.error} />}
        {active.result.code && <Typography.Text>确认编码 {active.result.code}</Typography.Text>}
        {active.result.business_id && <Typography.Text>业务记录 {active.result.business_id}</Typography.Text>}
        {Boolean(active.result.conflicts?.length) && <Alert showIcon type="warning" title={`有 ${active.result.conflicts?.length} 个图谱节点需核对`} />}
        <Form form={form} layout="vertical" disabled={Boolean(locked)}>
          <Form.Item name="action" label="审核结论" rules={[{ required: true }]}><Select options={reviewActions.filter(({ value }) =>
            (value !== 'create_business' || allowCreate.includes(active.category)) && (value !== 'create_local' || active.category === 'exam_basis') &&
            (active.category !== 'term_class' || !['alias_local', 'alias_business'].includes(value)) &&
            (value !== 'resolve_business' || active.publish_status === 'maintenance'))} /></Form.Item>
          {targets.includes(action) && <Form.Item name="target" label="标准词条" rules={[{ required: true }]}>
            <TermSelect key={active.category} category={active.category} suggestions={active.options} />
          </Form.Item>}
          {['create_business', 'create_local'].includes(action) && <>
            <Form.Item name="name" label="标准名称" rules={[{ required: true }]}><Input maxLength={200} /></Form.Item>
            <Form.Item name="new_code" label="正式编码" rules={[{ required: ['lab_sample', 'exam_basis'].includes(active.category) }]}>
              <Input maxLength={200} />
            </Form.Item>
            {['clinical_term', 'term_class'].includes(active.category) && <Form.Item name="class_id"
              label={active.category === 'clinical_term' ? '术语分类' : '上级分类'} rules={[{ required: active.category === 'clinical_term' }]}>
              <TermSelect category="term_class" idOnly />
            </Form.Item>}
            {active.category === 'term_class' && <Form.Item name="term_code_rule" label="术语编码规则"><Input maxLength={100} /></Form.Item>}
          </>}
          <Form.Item name="reviewer" label="审核人" rules={[{ required: true, whitespace: true }]}><Input maxLength={80} /></Form.Item>
          <Form.Item name="note" label="审核意见"><Input.TextArea maxLength={500} /></Form.Item>
        </Form>
        <Typography.Title level={5}>原文出处</Typography.Title>
        {evidence.map((source, index) => <div key={`${source.doc_id}-${index}`}>
          <Link to={`/knowledge-data/graph?${new URLSearchParams({ doc_id: source.doc_id })}`}>{source.title}</Link>
          <Typography.Text type="secondary"> {source.page_no ? `· 第 ${source.page_no} 页` : ''} {source.section}</Typography.Text>
          <Typography.Paragraph>{source.quote}</Typography.Paragraph>
        </div>)}
      </Space>}
    </Drawer>
    <Modal title={`批量${batchLabel('create_local')}（${selectedKeys.length} 条）`} open={coding} okText="确认执行" confirmLoading={busy}
      onCancel={() => setCoding(false)} onOk={() => void submitCodes()} styles={{ body: { maxHeight: '60vh', overflowY: 'auto' } }}>
      <Typography.Paragraph type="secondary">
        检查所见没有外部标准字典，每条候选都要填写正式编码；将作用于 {selectedKeys.length} 条候选。
      </Typography.Paragraph>
      <Form form={codeForm} layout="vertical">
        <Form.List name="codes">{(fields) => fields.map((field) => <Space key={field.key} align="baseline">
          <Typography.Text style={{ minWidth: 160 }}>{selected[field.name]?.raw}</Typography.Text>
          <Form.Item name={[field.name, 'code']} label="正式编码" rules={[{ required: true, whitespace: true }, {
            validator: async (_, value: string = '') => {
              const typed: (string | undefined)[] = (codeForm.getFieldValue('codes') ?? []).map((row: { code?: string }) => row.code?.trim());
              if (value.trim() && typed.filter((code) => code === value.trim()).length > 1) throw new Error('正式编码重复');
            },
          }]}><Input maxLength={200} /></Form.Item>
        </Space>)}</Form.List>
      </Form>
    </Modal>
    <Modal title={batchResult?.title} open={Boolean(batchResult)} footer={null} width={560}
      onCancel={() => setBatchResult(undefined)}>
      {batchResult?.rows.map((row, index) => <div key={`${row.raw}-${index}`}>
        <Typography.Text strong>{row.raw}</Typography.Text>
        <Typography.Text type="danger"> {row.error}</Typography.Text>
      </div>)}
    </Modal>
  </div>;
}
