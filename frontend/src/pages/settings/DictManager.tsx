import { CloudDownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import { Alert, Badge, Button, Card, Space, Table, Typography, message } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api/client';

/** Oracle 字典源（与后端 ORACLE_DICT_SOURCES 一致） */
const DICT_SOURCES: { code: string; table: string; label: string }[] = [
  { code: 'ICD10_DICT', table: 'K_ICD10_DICT', label: 'ICD10 疾病' },
  { code: 'KNOWLEDGE_DRUG', table: 'K_DRUG_DICT', label: '药品' },
  { code: 'KNOWLEDGE_SYMPTOM', table: 'K_SYMPTOM_DICT', label: '症状' },
  { code: 'KNOWLEDGE_LAB_ITEM', table: 'K_LAB_ITEM_DICT', label: '检验' },
  { code: 'KNOWLEDGE_LAB_SUBITEM', table: 'K_LAB_SUBITEM_DICT', label: '检验项目指标' },
  { code: 'KNOWLEDGE_EXAM', table: 'K_EXAM_ITEM_DICT', label: '检查' },
  { code: 'KNOWLEDGE_TREATMENT', table: 'K_TREATMENT_DICT', label: '治疗' },
  { code: 'KNOWLEDGE_OPERATION', table: 'K_OPERATION_HANDLE_DICT', label: '手术/操作' },
];

/** 字典枚举 → 镜像 category（与后端 ORACLE_DICT_SOURCES 一致） */
const CODE_TO_CATEGORY: Record<string, string> = {
  ICD10_DICT: 'disease',
  KNOWLEDGE_DRUG: 'drug',
  KNOWLEDGE_SYMPTOM: 'symptom',
  KNOWLEDGE_LAB_ITEM: 'lab',
  KNOWLEDGE_LAB_SUBITEM: 'lab_subitem',
  KNOWLEDGE_EXAM: 'exam',
  KNOWLEDGE_TREATMENT: 'treatment',
  KNOWLEDGE_OPERATION: 'procedure',
};

interface DictStatus {
  mirror_rows: Record<string, number>;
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

export function DictManager() {
  const [status, setStatus] = useState<DictStatus | null>(null);
  const [importing, setImporting] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, ImportResult | 'failed'>>({});
  const [importingAll, setImportingAll] = useState(false);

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
      // axios 错误按形状收窄读取 detail，不对外部输入做内联断言。
      let detail = '未知错误';
      if (err && typeof err === 'object' && 'response' in err) {
        const resp = (err as { response?: unknown }).response;
        if (resp && typeof resp === 'object' && 'data' in resp) {
          const data = (resp as { data?: unknown }).data;
          if (data && typeof data === 'object' && 'detail' in data) {
            const d = (data as { detail?: unknown }).detail;
            if (typeof d === 'string' && d) detail = d;
          }
        }
      } else if (err instanceof Error && err.message) {
        detail = err.message;
      }
      message.error(`导入失败：${detail}`);
    } finally {
      setImporting(null);
      refreshStatus();
    }
  };

  const importAll = async () => {
    setImportingAll(true);
    for (const src of DICT_SOURCES) {
      // 串行执行：Oracle 连接是独占的，并发导入会互相挤连接池。
      await importOne(src.code);
    }
    setImportingAll(false);
    message.success('全部字典导入完成（停用词条已在镜像中清理）');
  };

  const categoryLabel: Record<string, string> = {
    disease: '疾病(ICD10)', drug: '药品', symptom: '症状', lab: '检验',
    exam: '检查', treatment: '治疗', procedure: '手术/操作',
  };

  const columns = [
    {
      title: '字典',
      dataIndex: 'label',
      width: 130,
      render: (v: string) => <Typography.Text strong>{v}</Typography.Text>,
    },
    {
      title: 'Oracle 源表',
      dataIndex: 'table',
      width: 220,
      render: (v: string) => <Typography.Text code style={{ fontSize: 12 }}>{v}</Typography.Text>,
    },
    {
      title: '镜像词条数',
      width: 120,
      render: (_: unknown, r: { code: string }) => {
        const cat = CODE_TO_CATEGORY[r.code] || '';
        const n = status?.mirror_rows?.[cat];
        return n === undefined ? <Typography.Text type="secondary">—</Typography.Text> : <Badge count={n} overflowCount={99999} color="#0E7490" />;
      },
    },
    {
      title: '上次导入',
      width: 200,
      render: (_: unknown, r: { code: string }) => {
        const res = results[r.code];
        if (res === 'failed') return <Typography.Text type="danger" style={{ fontSize: 12 }}>失败</Typography.Text>;
        if (!res) return <Typography.Text type="secondary" style={{ fontSize: 12 }}>未导入</Typography.Text>;
        return <Typography.Text style={{ fontSize: 12, color: '#059669' }}>拉取 {res.pulled} / 新增 {res.inserted} / 更新 {res.updated}</Typography.Text>;
      },
    },
    {
      title: '',
      width: 110,
      render: (_: unknown, r: { code: string }) => (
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
    <Card size="small" style={{ marginTop: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
        <Space direction="vertical" size={2}>
          <Typography.Text strong>字典镜像管理</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            从业务库 Oracle 拉取标准字典到本地镜像（抽取时实体链接直接命中，不回查业务库）。导入自动过滤 VALID_FLAG≠1 的停用词条并清理镜像
            {status ? `；当前带别名词条 ${status.synonym_terms ?? 0} 条（同义词来自 K_DICT_MAPPING_WORDS）` : ''}。
          </Typography.Text>
        </Space>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={refreshStatus}>刷新</Button>
          <Button
            type="primary"
            icon={<CloudDownloadOutlined />}
            loading={importingAll}
            disabled={Boolean(importing)}
            onClick={importAll}
          >
            一键全部导入
          </Button>
        </Space>
      </div>
      {status && !status.matcher_built && (
        <Alert
          type="warning"
          showIcon
          style={{ marginTop: 8 }}
          message="AC 匹配器未构建（依赖缺失或镜像为空），字典编码不会落库"
        />
      )}
      <Table
        size="small"
        columns={columns}
        dataSource={DICT_SOURCES}
        rowKey="code"
        pagination={false}
        style={{ marginTop: 8 }}
      />
    </Card>
  );
}
