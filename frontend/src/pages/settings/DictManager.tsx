import { CloudDownloadOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { Alert, Badge, Button, Card, Input, Space, Table, Tooltip, Typography, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';
import { tableDetailColumn } from '../../components/TableDetails';

/** Oracle 字典/知识源（与后端 dict_sources.py 一致；表名从 /dict/status 下发对齐） */
export const DICT_SOURCES: { code: string; table: string; label: string; category: string; local?: boolean }[] = [
  { code: 'ICD10_DICT', table: 'K_ICD10_DICT', label: 'ICD10 疾病', category: 'disease' },
  { code: 'KNOWLEDGE_DRUG', table: 'K_DRUG_DICT', label: '药品', category: 'drug' },
  { code: 'KNOWLEDGE_SYMPTOM', table: 'K_SYMPTOM_DICT', label: '症状', category: 'symptom' },
  { code: 'KNOWLEDGE_LAB_ITEM', table: 'K_LAB_ITEM_DICT', label: '检验', category: 'lab' },
  { code: 'KNOWLEDGE_LAB_SUBITEM', table: 'K_LAB_SUBITEM_DICT', label: '检验项目指标', category: 'lab_subitem' },
  { code: 'KNOWLEDGE_EXAM', table: 'K_EXAM_ITEM_DICT', label: '检查', category: 'exam' },
  { code: 'KNOWLEDGE_TREATMENT', table: 'K_TREATMENT_DICT', label: '治疗', category: 'treatment' },
  { code: 'KNOWLEDGE_OPERATION', table: 'K_OPERATION_HANDLE_DICT', label: '手术/操作', category: 'procedure' },
  // 中医知识（业务库 K_KNOWLEDGE TYPE=24，方剂/中成药；无标准码列，code=业务库 ID）
  { code: 'TCM_KNOWLEDGE', table: 'K_KNOWLEDGE (TYPE=24)', label: '中医方剂/中成药', category: 'tcm' },
];

const CATEGORY_LABEL: Record<string, string> = {
  disease: '疾病(ICD10)', drug: '药品', symptom: '症状', lab: '检验',
  lab_subitem: '检验项目指标', exam: '检查', exam_basis: '检查所见(本地)',
  treatment: '治疗', procedure: '手术/操作', tcm: '中医',
};

interface DictStatus {
  mirror_rows: Record<string, number>;
  last_import?: Record<string, string>;
  total: number;
  matcher_terms: number;
  matcher_built: boolean;
  synonym_terms?: number;
}

interface ImportResult {
  dict_code: string;
  pulled: number;
  inserted: number;
  updated: number;
}

interface DictTermRow {
  id: string;
  code: string;
  term: string;
  synonyms: string[];
  category: string;
  updated_at: string;
}

function formatTime(value?: string): string {
  if (!value) return '—';
  return value.replace('T', ' ').replace('Z', '').slice(0, 16);
}

/** axios 错误按形状收窄读取 detail，失败回退 Error.message。 */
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

/** 单个字典类别的词条检索：作为对应字典行的展开内容，天然只查本类别。 */
function CategoryTermSearch({ category }: { category: string }) {
  const [rows, setRows] = useState<DictTermRow[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);

  const search = useCallback((q: string) => {
    setLoading(true);
    api.get<{ total: number; items: DictTermRow[] }>('/dict/terms', {
      params: { q: q || undefined, category, limit: 20 },
    })
      .then((res) => { setRows(res.data.items); setTotal(res.data.total); })
      .catch(() => message.error('词条查询失败'))
      .finally(() => setLoading(false));
  }, [category]);

  // 展开即加载前 20 条，省得用户先敲关键词才知道这里有什么。
  useEffect(() => { search(''); }, [search]);

  const columns = [
    { title: '词条', dataIndex: 'term', ellipsis: true },
    {
      title: '编码', dataIndex: 'code', width: 160, ellipsis: true,
      render: (v: string) => <Typography.Text code style={{ fontSize: 12 }}>{v || '—'}</Typography.Text>,
    },
    {
      title: '别名', dataIndex: 'synonyms', ellipsis: true,
      render: (v: string[]) => (v?.length
        ? <Tooltip title={v.join('、')}><span>{v.slice(0, 3).join('、')}{v.length > 3 ? ` 等${v.length}个` : ''}</span></Tooltip>
        : <Typography.Text type="secondary">—</Typography.Text>),
    },
    {
      title: '更新时间', dataIndex: 'updated_at', width: 150,
      render: (v: string) => <Typography.Text type="secondary" style={{ fontSize: 12 }}>{formatTime(v)}</Typography.Text>,
    },
  ];

  return (
    <div style={{ padding: '4px 0 8px 32px' }}>
      <Input.Search
        allowClear
        enterButton
        prefix={<SearchOutlined />}
        placeholder={`在「${CATEGORY_LABEL[category] || category}」里搜词条 / 编码 / 别名`}
        onSearch={search}
        style={{ maxWidth: 480, marginBottom: 8 }}
      />
      <Table
        size="small"
        rowKey="id"
        columns={columns}
        dataSource={rows}
        loading={loading}
        pagination={{ pageSize: 20, total, showTotal: (t) => `共 ${t} 条` }}
      />
    </div>
  );
}

/**
 * 字典镜像面板：业务库源导入（只读权威）+ 词条浏览（排查「为什么没挂码」）。
 * 传入 sourceCodes 时按知识包过滤（包内字典 tab）；不传显示全部源。
 * 词条搜索放在每一行字典的展开区里，按该行类别过滤。
 */
export function DictManager({ sourceCodes }: { sourceCodes?: string[] }) {
  const [status, setStatus] = useState<DictStatus | null>(null);
  const [importing, setImporting] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, ImportResult | 'failed'>>({});
  const [importingAll, setImportingAll] = useState(false);

  const visibleSources = sourceCodes
    ? DICT_SOURCES.filter((s) => sourceCodes.includes(s.code))
    : DICT_SOURCES;

  const refreshStatus = useCallback(() => {
    api.get<DictStatus>('/dict/status')
      .then((res) => setStatus(res.data))
      .catch(() => message.error('字典镜像状态读取失败'));
  }, []);

  useEffect(() => { refreshStatus(); }, [refreshStatus]);

  const importOne = async (code: string) => {
    setImporting(code);
    try {
      const res = await api.post<ImportResult>(`/dict/import-oracle`, null, { params: { dict_code: code } });
      setResults((prev) => ({ ...prev, [code]: res.data }));
      message.success(`「${DICT_SOURCES.find((s) => s.code === code)?.label}」导入完成：拉取 ${res.data.pulled}，新增 ${res.data.inserted}，更新 ${res.data.updated}`);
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
    for (const src of visibleSources) {
      // 串行执行：Oracle 连接是独占的，并发导入会互相挤连接池。
      await importOne(src.code);
    }
    setImportingAll(false);
    message.success('全部源导入完成（停用词条已在镜像中清理）');
  };

  const columns = [
    {
      title: '字典',
      dataIndex: 'label',
      width: 150,
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: '业务库源表',
      dataIndex: 'table',
      width: 220,
      render: (v: string) => <Typography.Text code style={{ fontSize: 12 }}>{v}</Typography.Text>,
    },
    {
      title: '镜像词条数',
      width: 120,
      render: (_: unknown, r: (typeof DICT_SOURCES)[number]) => {
        const n = status?.mirror_rows?.[r.category];
        return n === undefined ? <Typography.Text type="secondary">—</Typography.Text> : <Badge count={n} overflowCount={99999} color="#0E7490" />;
      },
    },
    {
      title: '最近导入',
      width: 260,
      render: (_: unknown, r: (typeof DICT_SOURCES)[number]) => {
        const res = results[r.code];
        if (res === 'failed') return <Typography.Text type="danger" style={{ fontSize: 12 }}>失败</Typography.Text>;
        if (res) return (
          <Typography.Text style={{ fontSize: 12, color: '#059669' }}>
            本次 · 拉取 {res.pulled} / 新增 {res.inserted} / 更新 {res.updated}
          </Typography.Text>
        );
        const lastAt = status?.last_import?.[r.category];
        if (lastAt) return <Typography.Text type="secondary" style={{ fontSize: 12 }}>{formatTime(lastAt)}</Typography.Text>;
        const n = status?.mirror_rows?.[r.category] ?? 0;
        return <Typography.Text type="secondary" style={{ fontSize: 12 }}>{n > 0 ? '已导入' : '未导入'}</Typography.Text>;
      },
    },
    {
      title: '',
      width: 110,
      render: (_: unknown, r: (typeof DICT_SOURCES)[number]) => (
        <Button
          size="small"
          icon={<CloudDownloadOutlined />}
          loading={importing === r.code}
          disabled={importingAll && importing !== r.code}
          onClick={() => importOne(r.code)}
        >
          导入
        </Button>
      ),
    },
  ];

  return (
    <Card size="small">
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="业务库字典为唯一权威：本地只读，词条增改请在 CDSS 系统维护后点击「导入」刷新镜像。点击「查看词条」可搜索字典内容。"
      />
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
        <Space direction="vertical" size={2}>
          <Typography.Text strong>字典镜像 · 共 {status?.total ?? '—'} 词条</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            AC 匹配器 {status?.matcher_built ? `已构建（${status.matcher_terms} 词条）` : '未构建'}；带别名词条 {status?.synonym_terms ?? 0}
          </Typography.Text>
        </Space>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={refreshStatus}>刷新</Button>
          <Button type="primary" icon={<CloudDownloadOutlined />} loading={importingAll} onClick={importAll}>
            一键导入{sourceCodes ? '本包' : '全部'}字典
          </Button>
        </Space>
      </div>
      <Table
        size="small"
        rowKey="code"
        columns={[...columns, tableDetailColumn<(typeof DICT_SOURCES)[number]>({
          label: '词条',
          title: row => `${row.label} · 词条查询`,
          content: row => <CategoryTermSearch category={row.category} />,
          width: 820,
        })]}
        dataSource={visibleSources}
        pagination={false}
      />
    </Card>
  );
}
