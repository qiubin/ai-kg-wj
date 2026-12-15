import { QueryBar, useQueryDraft } from '../../components/QueryBar';
import { CloudDownloadOutlined, DeleteOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Form, Input, Modal, Popconfirm, Select, Space, Tooltip, Typography, message } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';
import { api } from '../../api/client';
import type { DictSourceMeta } from '../../api/knowledge';
import { tableDetailColumn } from '../../components/TableDetails';
import { SeqTable } from '../../components/SeqTable';

/** 兜底源列表（/dict/status 返回后端权威 sources 前使用） */
export const DICT_SOURCES: { code: string; table: string; label: string; category: string; local?: boolean }[] = [
  { code: 'ICD10_DICT', table: 'K_ICD10_DICT', label: 'ICD10 疾病', category: 'disease' },
  { code: 'KNOWLEDGE_DRUG', table: 'K_DRUG_DICT', label: '药品', category: 'drug' },
  { code: 'KNOWLEDGE_SYMPTOM', table: 'K_SYMPTOM_DICT', label: '症状', category: 'symptom' },
  { code: 'KNOWLEDGE_LAB_ITEM', table: 'K_LAB_ITEM_DICT', label: '检验项目', category: 'lab' },
  { code: 'KNOWLEDGE_LAB_SUBITEM', table: 'K_LAB_SUBITEM_DICT', label: '检验项目指标', category: 'lab_subitem' },
  { code: 'KNOWLEDGE_EXAM', table: 'K_EXAM_ITEM_DICT', label: '检查项目', category: 'exam' },
  { code: 'KNOWLEDGE_TREATMENT', table: 'K_TREATMENT_DICT', label: '治疗', category: 'treatment' },
  { code: 'KNOWLEDGE_OPERATION', table: 'K_OPERATION_HANDLE_DICT', label: '手术/操作', category: 'procedure' },
  { code: 'KNOWLEDGE_LAB_SAMPLE', table: 'K_LAB_SAMPLE_DICT', label: '检验标本', category: 'lab_sample' },
  { code: 'CLINICAL_TERM', table: 'K_TERM', label: '诊疗术语', category: 'clinical_term' },
  { code: 'CLINICAL_TERM_CLASS', table: 'K_TERM_CLASS', label: '诊疗术语分类', category: 'term_class' },
  { code: 'TCM_KNOWLEDGE', table: 'K_KNOWLEDGE (TYPE=24)', label: '中医方剂/中成药', category: 'tcm' },
];

const DEFAULT_CATEGORY_LABEL: Record<string, string> = {
  disease: 'ICD10 疾病', drug: '药品', symptom: '症状', lab: '检验项目',
  lab_subitem: '检验项目指标', exam: '检查项目', exam_basis: '检查所见（本地词典）',
  treatment: '治疗', procedure: '手术/操作', tcm: '中医方剂/中成药',
};

interface DictStatus {
  mirror_rows: Record<string, number>;
  last_import?: Record<string, string>;
  total: number;
  matcher_terms: number;
  matcher_built: boolean;
  synonym_terms?: number;
  sources?: DictSourceMeta[];
  category_labels?: Record<string, string>;
}

interface ImportResult {
  dict_code: string;
  pulled: number;
  inserted: number;
  updated: number;
}

interface DictTermRow {
  id: string;
  business_id: string;
  code: string;
  term: string;
  synonyms: string[];
  category: string;
  updated_at: string;
  metadata?: { class_name?: string; parent_name?: string; term_code_rule?: string };
}

function formatTime(value?: string): string {
  if (!value) return '—';
  return value.replace('T', ' ').replace('Z', '').slice(0, 16);
}

function errDetail(err: unknown): string {
  if (err && typeof err === 'object' && 'response' in err) {
    const resp = err.response;
    if (resp && typeof resp === 'object' && 'data' in resp) {
      const data = resp.data;
      if (data && typeof data === 'object' && 'detail' in data) {
        const d = data.detail;
        if (typeof d === 'string' && d) return d;
      }
    }
  }
  return err instanceof Error && err.message ? err.message : '未知错误';
}

/** 单个字典类别的词条检索：支持服务端分页（offset/limit），本地类别支持增删词条。 */
export function CategoryTermSearch({
  category,
  label,
  editable = false,
  onMutated,
}: {
  category: string;
  label?: string;
  editable?: boolean;
  onMutated?: () => void;
}) {
  const [rows, setRows] = useState<DictTermRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [classId, setClassId] = useState<string>();
  const [termClasses, setTermClasses] = useState<DictTermRow[]>([]);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE);
  const [addOpen, setAddOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [addForm] = Form.useForm();

  const latestRequest = useRef(0);
  const fetchPage = useCallback((q: string, nextPage: number, nextSize: number) => {
    const request = ++latestRequest.current;
    setLoading(true);
    api.get<{ total: number; items: DictTermRow[] }>('/dict/terms', {
      params: {
        q: q || undefined,
        category,
        class_id: category === 'clinical_term' ? classId : undefined,
        limit: nextSize,
        offset: (nextPage - 1) * nextSize,
      },
    })
      .then((res) => {
        if (request !== latestRequest.current) return;
        setRows(res.data.items);
        setTotal(res.data.total);
      })
      .catch(() => { if (request === latestRequest.current) message.error('词条查询失败'); })
      .finally(() => { if (request === latestRequest.current) setLoading(false); });
  }, [category, classId]);

  useEffect(() => {
    if (category !== 'clinical_term') return;
    const controller = new AbortController();
    async function loadClasses() {
      const all: DictTermRow[] = [];
      let total: number;
      do {
        const response = await api.get<{ items: DictTermRow[]; total: number }>('/dict/terms', {
          params: { category: 'term_class', limit: 500, offset: all.length }, signal: controller.signal,
        });
        all.push(...response.data.items);
        total = response.data.total;
        if (!response.data.items.length) break;
      } while (all.length < total);
      setTermClasses(all);
    }
    void loadClasses().catch(() => { if (!controller.signal.aborted) void message.error('术语分类查询失败'); });
    return () => controller.abort();
  }, [category]);

  useEffect(() => {
    setPage(1);
    fetchPage(query, 1, pageSize);
  }, [category, query, pageSize, fetchPage]);

  const search = useQueryDraft({ query, classId }, { query: '', classId: undefined }, next => {
    const text = next.query.trim();
    setPage(1);
    if (text === query && next.classId === classId) fetchPage(text, 1, pageSize);
    setQuery(text);
    setClassId(next.classId);
  });

  const handleAddTerm = async () => {
    try {
      const values = await addForm.validateFields();
      setSaving(true);
      const synonyms = String(values.synonyms || '')
        .split(/[,，;；|、\n]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      await api.post('/dict/terms', {
        category,
        code: String(values.code || '').trim(),
        term: String(values.term || '').trim(),
        synonyms,
      });
      message.success('词条已新增');
      setAddOpen(false);
      addForm.resetFields();
      fetchPage(query, 1, pageSize);
      onMutated?.();
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(`新增失败：${errDetail(err)}`);
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteTerm = async (row: DictTermRow) => {
    try {
      await api.delete(`/dict/terms/${encodeURIComponent(row.id)}`);
      message.success(`已删除「${row.term}」`);
      fetchPage(query, page, pageSize);
      onMutated?.();
    } catch (err: unknown) {
      message.error(`删除失败：${errDetail(err)}`);
    }
  };

  const displayLabel = label || DEFAULT_CATEGORY_LABEL[category] || category;

  const columns: any[] = [
    { title: '标准词条', dataIndex: 'term', ellipsis: true },
    {
      title: '编码',
      dataIndex: 'code',
      width: 170,
      ellipsis: true,
      render: (v: string) => <span className="tpl-code">{v || '—'}</span>,
    },
    {
      title: '别名 / 同义词',
      dataIndex: 'synonyms',
      ellipsis: true,
      render: (v: string[]) => (v?.length
        ? <Tooltip title={v.join('、')}><span>{v.slice(0, 3).join('、')}{v.length > 3 ? ` 等${v.length}个` : ''}</span></Tooltip>
        : <span style={{ color: '#94a3b8' }}>—</span>),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 145,
      render: (v: string) => <span style={{ color: '#64748b', fontSize: 12 }}>{formatTime(v)}</span>,
    },
  ];

  if (category === 'clinical_term' || category === 'term_class') {
    columns.splice(2, 0, {
      title: category === 'clinical_term' ? '术语分类' : '上级分类',
      render: (_: unknown, row: DictTermRow) => row.metadata?.class_name || row.metadata?.parent_name || '—',
    });
  }

  if (editable) {
    columns.push({
      title: '操作',
      width: 80,
      align: 'right' as const,
      render: (_: unknown, row: DictTermRow) => (
        <Popconfirm
          title={`删除词条「${row.term}」？`}
          okText="删除"
          okType="danger"
          cancelText="取消"
          onConfirm={() => void handleDeleteTerm(row)}
        >
          <Button type="link" size="small" danger icon={<DeleteOutlined />}>删除</Button>
        </Popconfirm>
      ),
    });
  }

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, gap: 8, flexWrap: 'wrap' }}>
        <QueryBar {...search.bar} loading={loading}>
          <Input allowClear placeholder={`在「${displayLabel}」中搜索词条、编码或别名`}
            value={search.draft.query} onChange={e => search.update({ query: e.target.value })} style={{ width: 300 }} />
          {category === 'clinical_term' && <Select allowClear showSearch={SEARCHABLE_SELECT} placeholder="按分类及下级筛选"
            style={{ width: 180 }} value={search.draft.classId} onChange={value => search.update({ classId: value })}
            options={termClasses.map(item => ({
              value: item.business_id, label: item.metadata?.parent_name ? `${item.metadata.parent_name} / ${item.term}` : item.term,
            }))} />}
        </QueryBar>
        {editable && (
          <Button type="primary" size="small" icon={<PlusOutlined />} onClick={() => setAddOpen(true)}>
            新增本地词条
          </Button>
        )}
      </div>
      <SeqTable
        className="borderless-table"
        size="small"
        rowKey="id"
        columns={columns}
        dataSource={rows}
        loading={loading}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 20, 50, 100],
          showTotal: (t) => `共 ${t.toLocaleString()} 条`,
          onChange: (nextPage, nextSize) => {
            const sizeChanged = nextSize !== pageSize;
            const targetPage = sizeChanged ? 1 : nextPage;
            setPageSize(nextSize);
            setPage(targetPage);
            if (!sizeChanged) fetchPage(query, targetPage, nextSize);
          },
        }}
      />
      {editable && (
        <Modal
          title={`新增「${displayLabel}」词条`}
          open={addOpen}
          onOk={() => void handleAddTerm()}
          onCancel={() => setAddOpen(false)}
          confirmLoading={saving}
          okText="保存"
          cancelText="取消"
          destroyOnClose
        >
          <Form form={addForm} layout="vertical">
            <Form.Item name="term" label="标准词条" rules={[{ required: true, whitespace: true, message: '请输入标准词条' }]}>
              <Input placeholder="如：ST段抬高" />
            </Form.Item>
            <Form.Item name="code" label="标准编码" rules={[{ required: true, whitespace: true, message: '请输入标准编码' }]}>
              <Input placeholder="如：st段抬高" />
            </Form.Item>
            <Form.Item name="synonyms" label="别名 / 同义写法（逗号或换行分隔）">
              <Input.TextArea rows={3} placeholder="如：ST段弓背向上抬高, ST抬高" />
            </Form.Item>
          </Form>
        </Modal>
      )}
    </div>
  );
}

/**
 * 字典镜像面板（在知识包「字典数据」弹窗内展示）：支持按知识包过滤导入与分页查词。
 */
export function DictManager({
  sourceCodes,
  onImported,
}: {
  sourceCodes?: string[];
  onImported?: () => void;
}) {
  const [status, setStatus] = useState<DictStatus | null>(null);
  const [importing, setImporting] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, ImportResult | 'failed'>>({});
  const [importingAll, setImportingAll] = useState(false);

  const allSources = useMemo(() => {
    if (status?.sources?.length) {
      return status.sources.map((s) => ({
        code: s.code,
        table: s.display_table || s.table,
        label: s.label,
        category: s.category,
        source_kind: s.source_kind,
      }));
    }
    return DICT_SOURCES.map((s) => ({
      ...s,
      source_kind: s.code === 'TCM_KNOWLEDGE' ? 'oracle_knowledge' : 'oracle_dict',
    }));
  }, [status?.sources]);

  const visibleSources = useMemo(
    () => (sourceCodes ? allSources.filter((s) => sourceCodes.includes(s.code)) : allSources),
    [allSources, sourceCodes],
  );

  const refreshStatus = useCallback(() => {
    api.get<DictStatus>('/dict/status')
      .then((res) => setStatus(res.data))
      .catch(() => message.error('字典镜像状态读取失败'));
  }, []);

  useEffect(() => { refreshStatus(); }, [refreshStatus]);

  const importOne = async (code: string) => {
    setImporting(code);
    try {
      const res = await api.post<ImportResult>('/dict/import-oracle', null, { params: { dict_code: code } });
      setResults((prev) => ({ ...prev, [code]: res.data }));
      const label = allSources.find((s) => s.code === code)?.label || code;
      message.success(`「${label}」导入完成：拉取 ${res.data.pulled}，新增 ${res.data.inserted}，更新 ${res.data.updated}`);
      onImported?.();
    } catch (err: unknown) {
      setResults((prev) => ({ ...prev, [code]: 'failed' }));
      message.error(`导入失败：${errDetail(err)}`);
    } finally {
      setImporting(null);
      refreshStatus();
    }
  };

  const importAll = async () => {
    setImportingAll(true);
    let failed = 0;
    for (const src of visibleSources) {
      try {
        setImporting(src.code);
        const res = await api.post<ImportResult>('/dict/import-oracle', null, { params: { dict_code: src.code } });
        setResults((prev) => ({ ...prev, [src.code]: res.data }));
      } catch (err: unknown) {
        failed += 1;
        setResults((prev) => ({ ...prev, [src.code]: 'failed' }));
        message.error(`「${src.label}」导入失败：${errDetail(err)}`);
      }
    }
    setImporting(null);
    setImportingAll(false);
    refreshStatus();
    onImported?.();
    if (failed === 0) {
      message.success('全部源导入完成（停用词条已在镜像中清理）');
    } else {
      message.warning(`导入完成，其中 ${failed} 个源失败`);
    }
  };

  const columns = [
    {
      title: '字典源',
      dataIndex: 'label',
      width: 190,
      render: (v: string, r: (typeof allSources)[number]) => (
        <Space size={6} wrap>
          <span style={{ fontWeight: 500, color: '#0f172a' }}>{v}</span>
          {r.source_kind === 'oracle_knowledge' && <span className="tpl-pill tpl-pill-teal">知识表</span>}
        </Space>
      ),
    },
    {
      title: '业务源表',
      dataIndex: 'table',
      width: 220,
      render: (v: string) => <span className="tpl-code">{v}</span>,
    },
    {
      title: '镜像词条',
      width: 105,
      align: 'right' as const,
      render: (_: unknown, r: (typeof allSources)[number]) => {
        const n = status?.mirror_rows?.[r.category] ?? 0;
        return (
          <span style={{ fontVariantNumeric: 'tabular-nums', color: n > 0 ? '#0f172a' : '#d97706' }}>
            {n.toLocaleString()}
          </span>
        );
      },
    },
    {
      title: '最近导入',
      width: 220,
      render: (_: unknown, r: (typeof allSources)[number]) => {
        const res = results[r.code];
        if (res === 'failed') return <span style={{ fontSize: 12, color: '#ef4444' }}>导入失败</span>;
        if (res) {
          return (
            <span style={{ fontSize: 12, color: '#059669' }}>
              拉取 {res.pulled} / 新增 {res.inserted} / 更新 {res.updated}
            </span>
          );
        }
        const lastAt = status?.last_import?.[r.category];
        if (lastAt) return <span style={{ fontSize: 12, color: '#64748b' }}>{formatTime(lastAt)}</span>;
        const n = status?.mirror_rows?.[r.category] ?? 0;
        return <span style={{ fontSize: 12, color: '#94a3b8' }}>{n > 0 ? '已导入' : '未导入'}</span>;
      },
    },
    {
      title: '操作',
      width: 90,
      align: 'right' as const,
      render: (_: unknown, r: (typeof allSources)[number]) => (
        <Button
          size="small"
          type="link"
          icon={<CloudDownloadOutlined />}
          loading={importing === r.code}
          disabled={importingAll && importing !== r.code}
          onClick={() => void importOne(r.code)}
        >
          导入
        </Button>
      ),
    },
  ];

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 12, flexWrap: 'wrap' }}>
        <div className="tpl-meta-row" style={{ marginTop: 0 }}>
          <span>本地镜像 <strong style={{ color: '#0f172a' }}>{(status?.total ?? 0).toLocaleString()}</strong> 词条</span>
          <span>
            AC 自动机 {status?.matcher_built ? `已就绪（${status.matcher_terms.toLocaleString()}）` : '将在抽取时构建'}
          </span>
          <span>带别名 {(status?.synonym_terms ?? 0).toLocaleString()}</span>
        </div>
        <Space size={8}>
          <Button size="small" icon={<ReloadOutlined />} onClick={refreshStatus}>刷新</Button>
          <Button
            size="small"
            type="primary"
            icon={<CloudDownloadOutlined />}
            loading={importingAll}
            disabled={visibleSources.length === 0}
            onClick={() => void importAll()}
          >
            一键导入{sourceCodes ? '本包' : '全部'}字典
          </Button>
        </Space>
      </div>
      <SeqTable
        className="borderless-table"
        size="small"
        rowKey="code"
        columns={[...columns, tableDetailColumn<(typeof allSources)[number]>({
          label: '词条',
          title: row => `${row.label} · 词条查询`,
          content: row => <CategoryTermSearch category={row.category} label={row.label} />,
          width: 860,
        })]}
        dataSource={visibleSources}
        pagination={{ defaultPageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
        locale={{ emptyText: <Typography.Text type="secondary">该知识包尚未绑定业务字典源</Typography.Text> }}
      />
    </div>
  );
}
