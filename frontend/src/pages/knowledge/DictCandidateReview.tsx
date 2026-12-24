import { QueryBar, useQueryDraft } from '../../components/QueryBar';
import { Alert, Button, Form, Input, Modal, Popconfirm, Segmented, Select, Space, Tag, Typography, message } from 'antd';
import { SeqTable } from '../../components/SeqTable';
import { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api } from '../../api/client';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';

type Term = { id?: string; business_id: string; code: string; term: string; suggested?: boolean; metadata?: {
  contexts?: { sample_id: string; method: string; unit: string }[];
} };
type Candidate = {
  id: string; raw: string; category: string; category_label: string; kind: string; scope: string;
  dict_code?: string; dict_name?: string; source_kind?: string;
  can_create_business?: boolean; can_create_local?: boolean;
  business_class_field?: string; business_class_label?: string; business_class_required?: boolean;
  options: Term[]; source_count: number; review_status: string; publish_status: string;
  reviewed_by: string; error: string; decision: Partial<Review>;
  result: { code?: string; business_id?: string; updated_nodes?: number; conflicts?: string[] };
};
type Evidence = { doc_id: string; title: string; page_no: number; section: string; quote: string };
type Review = { action: string; reviewer: string; target_id?: string; target_code?: string; target?: string;
  target_term?: string; name?: string; new_code?: string; class_id?: string; operation_grade?: string;
  term_code_rule?: string; note?: string };

const kindLabels: Record<string, string> = {
  bind: '待绑定', alias: '新别名', missing: '疑似缺词', ambiguous: '编码冲突', suggest: '相近建议',
};
const stateMeta: Record<string, { label: string; color?: string }> = {
  pending: { label: '待审核', color: 'warning' },
  approved: { label: '待发布', color: 'processing' },
  published: { label: '已发布', color: 'success' },
  maintenance: { label: '转业务维护', color: 'orange' },
  rejected: { label: '已驳回' },
  resolved: { label: '无需审核', color: 'success' },
};
const stateFilters = ['pending', 'approved', 'published'];
// 本页只注册标准字典；同义词走「同义词管理」。
const actionLabels: Record<string, string> = {
  bind: '匹配已有词条（仅补编码）',
  create_business: '注册业务标准词条',
  create_local: '注册本地检查所见',
  alias_local: '发布为本地同义词（旧）',
  alias_business: '发布为业务同义词（旧）',
  maintenance: '转业务维护（旧）',
  resolve_business: '确认业务侧已补录（旧）',
  reject: '驳回（旧）',
};
const AUTO_CODE_CATEGORIES: Record<string, true> = {
  exam: true, lab: true, lab_subitem: true, drug: true, symptom: true, treatment: true,
};

function errorText(error: unknown) {
  if (error && typeof error === 'object' && 'response' in error) {
    const response = error.response;
    if (response && typeof response === 'object' && 'data' in response) {
      const data = response.data;
      if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') {
        return data.detail;
      }
    }
  }
  return '操作失败，请刷新后重试';
}

function candidateState(item: Candidate): string {
  if (item.review_status === 'resolved') return 'resolved';
  if (item.review_status === 'rejected') return 'rejected';
  if (item.publish_status === 'published') return 'published';
  if (item.publish_status === 'maintenance') return 'maintenance';
  if (item.review_status === 'approved') return 'approved';
  return 'pending';
}

function stateTag(item: Candidate) {
  const state = candidateState(item);
  const meta = stateMeta[state] ?? { label: state };
  return <Tag color={item.publish_status === 'failed' ? 'error' : meta.color} title={item.error || undefined}>
    {meta.label}
  </Tag>;
}

function actionLabel(action?: string) {
  return action ? actionLabels[action] ?? action : '—';
}

function canOpenCandidate(item: Candidate): boolean {
  return item.publish_status === 'published' || item.review_status === 'resolved'
    || Boolean(item.can_create_business || item.can_create_local) || item.options.length > 0;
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
      label: [term.term, term.code, !idOnly && term.business_id, term.suggested && '相近建议', ...new Set(
        (term.metadata?.contexts ?? []).map(({ method, unit }) => [method, unit].filter(Boolean).join(' ')),
      )].filter(Boolean).join(' · '),
    }))} />;
}

export function DictCandidateReview() {
  const [search, setSearch] = useSearchParams();
  const jobId = search.get('job_id') ?? '';
  const [items, setItems] = useState<Candidate[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [state, setState] = useState(jobId ? '' : 'pending');
  const [category, setCategory] = useState('');
  const [keyword, setKeyword] = useState('');
  const [categories, setCategories] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState<Candidate>();
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [businessClasses, setBusinessClasses] = useState<{ value: string; label: string }[]>([]);
  const [businessGrades, setBusinessGrades] = useState<{ value: string; label: string }[]>([]);
  const [classLoading, setClassLoading] = useState(false);
  const [mode, setMode] = useState<'register' | 'bind'>('register');
  const [form] = Form.useForm<Review>();
  const classCategory = active?.business_class_required && !['clinical_term', 'term_class'].includes(active.category)
    ? active.category : '';
  const pageSize = DEFAULT_TABLE_PAGE_SIZE;

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const { data } = await api.get<{ total: number; items: Candidate[] }>('/dict/candidates', {
        params: {
          category, status: '', state, job_id: jobId, q: keyword,
          limit: pageSize, offset: (page - 1) * pageSize,
        },
        signal,
      });
      setTotal(data.total);
      setItems(data.items);
    } catch (error) {
      if (!signal?.aborted) void message.error(errorText(error));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [category, jobId, keyword, page, state]);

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

  useEffect(() => {
    if (!classCategory || mode !== 'register') {
      setBusinessClasses([]);
      return;
    }
    const controller = new AbortController();
    setClassLoading(true);
    api.get<{ items: { value: string; label: string }[] }>('/dict/candidates/business-classes', {
      params: { category: classCategory }, signal: controller.signal,
    }).then(({ data }) => setBusinessClasses(data.items)).catch((error) => {
      if (!controller.signal.aborted) void message.error(errorText(error));
    }).finally(() => { if (!controller.signal.aborted) setClassLoading(false); });
    return () => controller.abort();
  }, [classCategory, mode]);

  useEffect(() => {
    if (classCategory !== 'procedure' || mode !== 'register') {
      setBusinessGrades([]);
      return;
    }
    const controller = new AbortController();
    api.get<{ items: { value: string; label: string }[] }>('/dict/candidates/business-grades', {
      params: { category: 'procedure' }, signal: controller.signal,
    }).then(({ data }) => setBusinessGrades(data.items)).catch((error) => {
      if (!controller.signal.aborted) void message.error(errorText(error));
    });
    return () => controller.abort();
  }, [classCategory, mode]);

  function open(item: Candidate) {
    setEvidence([]);
    setActive(item);
    form.resetFields();
    const saved = item.decision.action;
    setMode(saved === 'bind' ? 'bind'
      : saved === 'create_business' || saved === 'create_local' ? 'register'
        : item.can_create_business || item.can_create_local ? 'register' : 'bind');
    // 相近建议不是同名词条：不预选目标；本页优先注册标准词，只有明确的已有词才补编码。
    const first = item.options.length === 1 && item.kind !== 'suggest' ? item.options[0] : undefined;
    const selectedId = item.decision.target_id || first?.business_id;
    const selectedCode = item.decision.target_code || first?.code;
    form.setFieldsValue({
      ...item.decision, name: item.decision.name || item.raw, reviewer: item.reviewed_by,
      target: selectedId ? `id:${selectedId}` : selectedCode ? `code:${selectedCode}` : undefined,
    });
  }

  async function saveReview(): Promise<Candidate | undefined> {
    if (!active || busy) return undefined;
    let values: Review;
    try { values = await form.validateFields(); } catch { return undefined; }
    setBusy(true);
    try {
      const { target, ...decision } = values;
      const action = mode === 'bind' ? 'bind'
        : active.can_create_business ? 'create_business' : 'create_local';
      const { data } = await api.post<Candidate>(`/dict/candidates/${active.id}/review`, {
        ...decision, action,
        target_id: target?.startsWith('id:') ? target.slice(3) : '',
        target_code: target?.startsWith('code:') ? target.slice(5) : '',
      });
      setActive(data);
      await load();
      void message.success('审核建议已保存（未写入字典）');
      return data;
    } catch (error) {
      void message.error(errorText(error));
      return undefined;
    } finally {
      setBusy(false);
    }
  }

  async function runPublish(item: Candidate) {
    setBusy(true);
    try {
      const { data } = await api.post<Candidate>(`/dict/candidates/${item.id}/publish`);
      setActive(data);
      await load();
      if (data.publish_status === 'published') {
        void message.success(data.result.code ? `发布成功，业务编号：${data.result.code}` : '发布成功');
      } else void message.error(data.error || '发布失败');
    } catch (error) {
      void message.error(errorText(error));
    } finally {
      setBusy(false);
    }
  }

  function confirmPublish(item: Candidate) {
    const decision = item.decision ?? {};
    const name = decision.name || decision.target_term || item.raw;
    const code = decision.new_code || decision.target_code || item.result.code || '';
    const rows: [string, string][] = [
      ['目标字典', `${item.category_label}${item.dict_code ? `（${item.dict_code}）` : '（本地词典）'}`],
      ['写入方式', actionLabel(decision.action)],
      ['名称', name],
      ['编号', code || '发布后由业务系统生成'],
    ];
    const classLabel = businessClasses.find((option) => option.value === decision.class_id)?.label || decision.class_id;
    if (item.business_class_label && classLabel) rows.push([item.business_class_label, classLabel]);
    const gradeLabel = businessGrades.find((option) => option.value === decision.operation_grade)?.label
      || decision.operation_grade || '';
    if (gradeLabel) rows.push(['手术等级', gradeLabel]);
    Modal.confirm({
      title: '确认发布到字典？',
      okText: '确认发布',
      cancelText: '取消',
      width: 520,
      content: <div style={{ marginTop: 12 }}>
        <Typography.Paragraph type="secondary">
          发布后会写入目标字典并回写图谱节点编码，操作不可撤销。
        </Typography.Paragraph>
        {!code && <Typography.Paragraph type="secondary">
          编号在确认发布后由业务系统按字典序列生成，现在还没有。
        </Typography.Paragraph>}
        {rows.map(([label, value]) => <div key={label} style={{ display: 'flex', gap: 12, marginBottom: 6 }}>
          <span style={{ color: '#64748b', minWidth: 72 }}>{label}</span>
          <span style={{ fontWeight: label === '名称' || label === '编号' ? 600 : 400 }}>{value}</span>
        </div>)}
      </div>,
      onOk: () => runPublish(item),
    });
  }

  async function preparePublish() {
    const item = await saveReview();
    if (!item) return;
    if (item.review_status !== 'approved') {
      void message.info('当前审核建议不需要发布');
      return;
    }
    confirmPublish(item);
  }

  async function remove(item: Candidate) {
    try {
      await api.delete(`/dict/candidates/${encodeURIComponent(item.id)}`);
      if (active?.id === item.id) setActive(undefined);
      void message.success(`已删除候选「${item.raw}」`);
      await load();
    } catch (error) {
      void message.error(errorText(error));
    }
  }

  const filters = useQueryDraft({ keyword, state, category }, { keyword: '', state: 'pending', category: '' }, (next, reset) => {
    setKeyword(next.keyword);
    setState(next.state);
    setCategory(next.category);
    setPage(1);
    if (reset && jobId) setSearch({});
  });

  function clearJobFilter() {
    const next = new URLSearchParams(search);
    next.delete('job_id');
    next.delete('doc_id');
    setSearch(next);
    setPage(1);
  }

  const locked = active && (active.review_status === 'resolved'
    || ['published', 'publishing'].includes(active.publish_status));
  const canRegister = active ? Boolean(active.can_create_business || active.can_create_local) : false;
  const canBind = active ? active.options.length > 0
    || ['bind', 'alias', 'ambiguous', 'suggest'].includes(active.kind) : false;
  const hasClassField = active ? Boolean(active.business_class_required)
    || ['clinical_term', 'term_class'].includes(active.category) : false;
  const hasCodeField = active ? ['exam_basis', 'lab_sample', 'disease', 'clinical_term', 'term_class', 'procedure']
    .includes(active.category) : false;
  const nameFullWidth = active ? !hasClassField && !hasCodeField : false;
  const hasAction = mode === 'bind' ? canBind : canRegister;
  const publishable = Boolean(active) && !locked && hasAction;

  return <div className="tpl-main">
    <div className="tpl-main-header">
      <div>
        <h2 className="tpl-main-title">字典补充审核</h2>
        <div className="tpl-meta-row">
          <span>本页只注册标准字典；编码由业务系统生成。审核只保存建议，发布前再次确认名称和编号</span>
        </div>
      </div>
    </div>
    <div className="tpl-toolbar">
      <QueryBar {...filters.bar} loading={loading}>
        <Select showSearch={SEARCHABLE_SELECT} allowClear style={{ width: 185 }} value={filters.draft.category}
          onChange={value => filters.update({ category: value ?? '' })} options={[
            { value: '', label: '全部字典' }, ...Object.entries(categories).map(([value, label]) => ({ value, label })),
          ]} />
        <Select showSearch={SEARCHABLE_SELECT} allowClear style={{ width: 140 }} value={filters.draft.state}
          onChange={value => filters.update({ state: value ?? '' })} options={[
            { value: '', label: '全部状态' },
            ...stateFilters.map((value) => ({ value, label: stateMeta[value].label })),
          ]} />
        <Input value={filters.draft.keyword} placeholder="搜索原词" allowClear style={{ width: 220 }}
          onChange={e => filters.update({ keyword: e.target.value })} />
        {jobId && <Tag closable onClose={clearJobFilter} title={jobId}>抽取记录 {jobId.slice(0, 10)}…</Tag>}
      </QueryBar>
    </div>
    <div className="tpl-table-wrap">
      <SeqTable<Candidate> rowKey="id" size="middle" loading={loading} dataSource={items}
        pagination={{
          current: page, pageSize, total, showSizeChanger: false, onChange: setPage,
          showTotal: (count) => `共 ${count} 条`,
        }}
        columns={[
          { title: '原词', dataIndex: 'raw', width: 300, ellipsis: true },
          {
            title: '目标字典', dataIndex: 'category_label', width: 140,
          },
          { title: '候选类型', width: 110, render: (_, item) => item.review_status === 'resolved' ? '已匹配标准词' : kindLabels[item.kind] || item.kind },
          { title: '状态', width: 100, render: (_, item) => stateTag(item) },
          {
            title: '操作', width: 120, render: (_, item) => <Space size={2}>
              {canOpenCandidate(item) && <Button type="link" size="small" onClick={() => open(item)}>
                {item.publish_status === 'published' || item.review_status === 'resolved' ? '查看' : '审核'}
              </Button>}
              <Popconfirm
                title={`删除候选「${item.raw}」？`}
                description="只删除待审/待发布候选，已发布记录保留。"
                okText="删除" okType="danger" cancelText="取消"
                disabled={item.publish_status === 'published' || item.publish_status === 'publishing'}
                onConfirm={() => void remove(item)}
              >
                <Button type="link" size="small" danger
                  disabled={item.publish_status === 'published' || item.publish_status === 'publishing'}>
                  删除
                </Button>
              </Popconfirm>
            </Space>,
          },
        ]} />
    </div>
    <Modal title={active?.raw} open={Boolean(active)} onCancel={() => setActive(undefined)}
      width="min(1040px, 96vw)" centered
      footer={active && <Space>
        <Button onClick={() => setActive(undefined)}>{locked ? '关闭' : '取消'}</Button>
        {!locked && hasAction && <Button loading={busy} onClick={() => void saveReview()}>保存</Button>}
        {publishable && <Button type="primary" loading={busy} onClick={() => void preparePublish()}>
          {active.publish_status === 'failed' ? '重试发布' : '发布'}
        </Button>}
      </Space>}>
      {active && <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        <Space wrap>
          <Tag>{active.category_label}</Tag>
          <Tag>{active.review_status === 'resolved' ? '已匹配标准词' : kindLabels[active.kind] || active.kind}</Tag>
          {stateTag(active)}
        </Space>
        <Typography.Text type="secondary">
          目标字典：{active.dict_name || active.category_label}（{active.dict_code || '本地词典'}）
          {active.business_class_label ? ` · ${active.business_class_label}` : ''}
        </Typography.Text>
        {canRegister && canBind && <Segmented value={mode}
          onChange={(value) => setMode(value === 'bind' ? 'bind' : 'register')}
          options={[
            { label: '注册新标准词', value: 'register' },
            { label: '匹配已有词条', value: 'bind' },
          ]} />}
        {active.kind === 'suggest' && <Typography.Text type="warning">
          这里只有相近词条，不是同名词条；如确需绑定请切到「匹配已有词条」显式选择。
        </Typography.Text>}
        {active.error && <Alert type="error" showIcon title={active.error} />}
        {active.result.code && <Typography.Text>业务编码 {active.result.code}</Typography.Text>}
        {active.result.business_id && <Typography.Text>业务记录 {active.result.business_id}</Typography.Text>}
        {Boolean(active.result.conflicts?.length) && <Alert showIcon type="warning" title={`有 ${active.result.conflicts?.length} 个图谱节点需核对`} />}
        <Form form={form} layout="vertical" disabled={Boolean(locked)}
          style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', columnGap: 16 }}>
          {mode === 'bind' && <Form.Item name="target" label="匹配到已有词条" rules={[{ required: true }]}
            extra="只回写编码，不新增字典词条" style={{ gridColumn: '1 / -1' }}>
            <TermSelect key={active.category} category={active.category} suggestions={active.options} />
          </Form.Item>}
          {mode === 'register' && <>
            <Form.Item name="name" label="标准名称" rules={[{ required: true }]}
              style={nameFullWidth ? { gridColumn: '1 / -1' } : undefined}><Input maxLength={200} /></Form.Item>
            {active.business_class_required && !['clinical_term', 'term_class'].includes(active.category) &&
              <Form.Item name="class_id" label={active.business_class_label || '业务分类'} rules={[{ required: true }]}>
                <Select showSearch loading={classLoading} options={businessClasses}
                  placeholder={`请选择${active.business_class_label || '业务分类'}`} />
              </Form.Item>}
            {['clinical_term', 'term_class'].includes(active.category) && <Form.Item name="class_id"
              label={active.category === 'clinical_term' ? '术语分类' : '上级分类'} rules={[{ required: active.category === 'clinical_term' }]}>
              <TermSelect category="term_class" idOnly />
            </Form.Item>}
            {active.category === 'exam_basis' && <Form.Item name="new_code" label="正式编码" rules={[{ required: true }]}>
              <Input maxLength={200} />
            </Form.Item>}
            {active.category === 'lab_sample' && <Form.Item name="new_code" label="正式编码" rules={[{ required: true }]}
              extra="检验标本没有序列规则，必须填写编码">
              <Input maxLength={200} />
            </Form.Item>}
            {active.category === 'disease' && <Form.Item name="new_code" label="ICD-10 编码" rules={[{ required: true }]}
              extra="填写标准 ICD-10 编码，业务系统不生成">
              <Input maxLength={200} />
            </Form.Item>}
            {active.category === 'procedure' && <Form.Item name="operation_grade" label="手术等级">
              <Select showSearch options={businessGrades} placeholder="请选择手术等级" allowClear />
            </Form.Item>}
            {active.category === 'procedure' && <Form.Item name="new_code" label="手术编码（ICD-9）" rules={[{ required: true }]}
              extra="业务系统不生成编码">
              <Input maxLength={200} />
            </Form.Item>}
            {['clinical_term', 'term_class'].includes(active.category) && <Form.Item name="new_code" label="正式编码"
              extra="留空则按术语分类的编码规则生成">
              <Input maxLength={200} />
            </Form.Item>}
            {AUTO_CODE_CATEGORIES[active.category] && <Typography.Text type="secondary" style={{ gridColumn: '1 / -1' }}>
              编码由业务系统按字典序列自动生成，发布后回显。
            </Typography.Text>}
            {active.category === 'term_class' && <Form.Item name="term_code_rule" label="术语编码规则"><Input maxLength={100} /></Form.Item>}
          </>}
          <Form.Item name="reviewer" label="审核人" rules={[{ required: true, whitespace: true }]}><Input maxLength={80} /></Form.Item>
          <Form.Item name="note" label="审核意见" style={{ gridColumn: '1 / -1' }}><Input.TextArea maxLength={500} /></Form.Item>
        </Form>
        <Typography.Title level={5}>原文出处</Typography.Title>
        {evidence.map((source, index) => <div key={`${source.doc_id}-${index}`}>
          <Link to={`/knowledge-data/graph?${new URLSearchParams({ doc_id: source.doc_id })}`}>{source.title}</Link>
          <Typography.Text type="secondary"> {source.page_no ? `· 第 ${source.page_no} 页` : ''} {source.section}</Typography.Text>
          <Typography.Paragraph>{source.quote}</Typography.Paragraph>
        </div>)}
      </Space>}
    </Modal>
  </div>;
}
