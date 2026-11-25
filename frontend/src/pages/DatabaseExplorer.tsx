import {
  CheckOutlined,
  ClearOutlined,
  ClockCircleOutlined,
  CopyOutlined,
  DatabaseOutlined,
  DownloadOutlined,
  EyeOutlined,
  InfoCircleOutlined,
  PlayCircleOutlined,
  ProfileOutlined,
  ReloadOutlined,
  SearchOutlined,
  TableOutlined
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Drawer,
  Empty,
  Input,
  Modal,
  Space,
  Spin,
  Table,
  Tag,
  Tooltip,
  Typography,
  message
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useMemo, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../utils/tablePagination';
import { executeQuery, getTables, QueryResult, TableInfo } from '../api/dbExplorer';

const { Title, Text } = Typography;

const TABLE_DESCRIPTIONS: Record<string, string> = {
  documents: '文档记录表，存储上传的文档基本信息及解析状态。',
  chunks: '文档切片表，存储文档解析分块后的段落文本及位置。',
  eval_cases: '评估用例表，存储预期的问答对及关键词，用于评测。',
  query_logs: '查询日志表，存储用户提问及模型回答和引用的分块。',
  knowledge_templates: '知识模板表，定义抽取所用的实体、关系及属性结构。',
  knowledge_items: '知识实例表，存储从文档中抽取出的具体知识记录。',
  knowledge_sections: '知识目录表，存储知识实例对应的长文本块内容。',
  knowledge_properties: '知识属性表，存储知识实例的短文本属性键值对。',
  knowledge_merged_items: '知识合并表，存储多文档合并后的知识条目及冲突字段。',
  knowledge_extraction_jobs: '知识抽取任务表，记录文档抽取进度、状态与统计结果。',
  prompt_configs: '全局提示词配置表，存储系统各类抽取的默认Prompt。',
  sys_configs: '系统配置表，存储LLM模型API及路由参数。',
  kg_node_classes: '图谱节点类模板表，定义节点类型编码、名称及字段载荷。',
  kg_relation_templates: '图谱关系模板表，定义关系编码、起止节点类型及字段载荷。',
  kg_nodes: '图谱节点实例表，存储实体名称、属性、证据、质量评分与同步状态。',
  kg_relationships: '图谱关系实例表，存储节点间关系、属性、证据与同步状态。',
  crawler_tasks: '爬虫任务表，记录抓取任务配置、进度与失败数量。',
  crawler_results: '爬虫结果表，存储抓取页面的标题、正文及入库文档关联。',
  business_sync_log: '业务同步日志表，记录本地实体与业务库记录的同步批次。',
  extraction_cache: '抽取缓存表，按 cache_key 缓存抽取结果以减少重复调用。',
  nlp_lexicon_terms: 'NLP 词表，存储疾病/症状等术语、同义词及 ICD 分类。',
  nlp_facts: 'NLP 事实表，存储从病历文本中识别的实体指称、位置与置信度。',
  nlp_rules: 'NLP 规则表，存储后处理规则模式、动作与优先级配置。',
  nlp_batch_jobs: 'NLP 批处理任务表，记录批量处理的进度与错误信息。',
  nlp_batch_items: 'NLP 批处理明细表，记录每个患者/就诊文本的处理状态。',
  chunks_fts: '全文检索虚拟表（FTS5），为切片内容提供关键词检索能力。'
};

// SQLite FTS5 的 shadow table，属于索引内部实现，默认不展示。
const FTS_SHADOW_TABLE = /_fts_(data|idx|content|docsize|config)$/;

const MONO_FONT = 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace';

function describeTable(name: string) {
  return TABLE_DESCRIPTIONS[name] || '暂无表功能说明';
}

function cellText(value: unknown): string {
  if (value === null || value === undefined) return 'NULL';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

// Copy/export keeps NULL as an empty field instead of the literal "NULL".
function exportText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

// Timestamps come from SQLite as UTC ISO strings ("2026-07-03T09:57:37.683976Z").
// Only columns that look temporal are reformatted, so prose that happens to
// contain a date is left untouched.
const DATE_TIME_COLUMN = /(^|_)(date|time)$|_at$/i;
const ISO_DATE_TIME = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/;

function formatDateTime(value: unknown, column: string): string | null {
  if (typeof value !== 'string' || !DATE_TIME_COLUMN.test(column)) return null;
  const raw = value.trim();
  if (!ISO_DATE_TIME.test(raw)) return null;
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return null;
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function displayText(column: string, value: unknown): string {
  return formatDateTime(value, column) ?? cellText(value);
}

// Copy/export JSON fields as pretty JSON; everything else keeps its raw value.
function clipboardText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'object') return JSON.stringify(value, null, 2);
  if (typeof value === 'string' && /^\s*[\[{]/.test(value)) {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      // not valid JSON, fall through to the raw string
    }
  }
  return String(value);
}

function displayWidth(text: string): number {
  let width = 0;
  for (const char of text) {
    width += /[\u3000-\u9fff\uff00-\uffef]/.test(char) ? 2 : 1;
  }
  return width;
}

function renderCell(column: string, value: unknown) {
  if (value === null || value === undefined) {
    return <span style={{ color: '#94a3b8', fontStyle: 'italic' }}>NULL</span>;
  }
  const formatted = formatDateTime(value, column);
  const text = formatted ?? cellText(value);
  const looksJson = typeof value === 'string' && /^\s*[\[{]/.test(text);
  return (
    <span
      title={formatted ? String(value) : text}
      style={{
        fontFamily: looksJson ? MONO_FONT : undefined,
        fontVariantNumeric: formatted ? 'tabular-nums' : undefined
      }}
    >
      {text}
    </span>
  );
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(textarea);
    return ok;
  }
}

export function DatabaseExplorer() {
  const [tables, setTables] = useState<TableInfo[]>([]);
  const [tablesLoading, setTablesLoading] = useState(false);
  const [selectedTable, setSelectedTable] = useState<TableInfo | null>(null);
  const [keyword, setKeyword] = useState('');
  const [showInternalTables, setShowInternalTables] = useState(false);
  const [query, setQuery] = useState('');
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<QueryResult | null>(null);
  const [resultVersion, setResultVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [schemaTable, setSchemaTable] = useState<TableInfo | null>(null);
  const [schemaCopied, setSchemaCopied] = useState(false);
  const [detailRow, setDetailRow] = useState<{ row: Record<string, any>; index: number } | null>(null);

  useEffect(() => {
    fetchTables();
  }, []);

  const fetchTables = async () => {
    setTablesLoading(true);
    try {
      const data = await getTables();
      setTables(data.tables || []);
    } catch {
      message.error('获取表结构失败');
    } finally {
      setTablesLoading(false);
    }
  };

  const handleRunQuery = async () => {
    const sql = query.trim();
    if (!sql) {
      message.warning('请输入 SQL 语句');
      return;
    }
    setRunning(true);
    setError(null);
    setDetailRow(null);
    const startedAt = performance.now();
    try {
      const res = await executeQuery(sql);
      setResult(res);
      setResultVersion(v => v + 1);
      setElapsed(performance.now() - startedAt);
    } catch (err: any) {
      setResult(null);
      setElapsed(null);
      setError(err?.response?.data?.detail || err?.message || '执行失败');
    } finally {
      setRunning(false);
    }
  };

  const handleTableClick = (table: TableInfo) => {
    setSelectedTable(table);
    setQuery(`SELECT * FROM ${table.name} LIMIT 100;`);
  };

  const openSchema = (table: TableInfo) => {
    setSchemaCopied(false);
    setSchemaTable(table);
  };

  const handleCopySchema = async () => {
    if (!schemaTable) return;
    const ok = await copyText(schemaTable.schema || '');
    if (ok) {
      setSchemaCopied(true);
      message.success('建表语句已复制');
    } else {
      message.error('复制失败');
    }
  };

  const internalTableCount = useMemo(
    () => tables.filter(table => FTS_SHADOW_TABLE.test(table.name)).length,
    [tables]
  );

  const visibleTables = useMemo(() => {
    const key = keyword.trim().toLowerCase();
    return tables.filter(table => {
      if (!showInternalTables && FTS_SHADOW_TABLE.test(table.name)) return false;
      if (!key) return true;
      return (
        table.name.toLowerCase().includes(key) ||
        describeTable(table.name).toLowerCase().includes(key)
      );
    });
  }, [tables, keyword, showInternalTables]);

  const copyValue = async (label: string, value: unknown) => {
    const ok = await copyText(clipboardText(value));
    ok ? message.success(`${label} 已复制`) : message.error('复制失败');
  };

  const columns: ColumnsType<Record<string, any>> = useMemo(() => {
    if (!result?.columns) return [];
    const rows = result.data ?? [];
    return result.columns.map(col => {
      const contentWidth = rows
        .slice(0, 30)
        .reduce((max, row) => Math.max(max, displayWidth(displayText(col, row[col]))), displayWidth(col));
      return {
        title: col,
        dataIndex: col,
        key: col,
        width: Math.min(300, Math.max(96, contentWidth * 7.2 + 32)),
        ellipsis: true,
        render: (value: unknown) => {
          const text = displayText(col, value);
          // Long values, JSON payloads and timestamps are the ones that are
          // clipped or need their raw form; short cells stay easy to select.
          const copyable = text.length > 24 || /^\s*[\[{]/.test(text) || Boolean(formatDateTime(value, col));
          return (
            <span className="db-cell">
              {renderCell(col, value)}
              {copyable && (
                <Tooltip title="复制完整值">
                  <Button
                    type="text"
                    size="small"
                    className="db-cell-copy"
                    icon={<CopyOutlined />}
                    aria-label={`复制 ${col} 的值`}
                    onClick={async e => {
                      e.stopPropagation();
                      await copyValue(col, value);
                    }}
                    onDoubleClick={e => e.stopPropagation()}
                  />
                </Tooltip>
              )}
            </span>
          );
        }
      };
    });
  }, [result]);

  const rowCount = result?.data?.length ?? 0;
  const columnCount = result?.columns?.length ?? 0;
  // Stable keys for arbitrary SQL results (which may not expose an id column).
  const tableData = useMemo(
    () => (result?.data ?? []).map((row, index) => ({ ...row, __db_row_key__: index })),
    [result]
  );
  // Fixed layout keeps every column at its computed width; with `max-content`
  // a single long TEXT/JSON cell would otherwise blow the grid out to thousands
  // of pixels and hide the ellipsis.
  const tableScrollWidth = useMemo(
    () => columns.reduce((sum, column) => sum + (Number(column.width) || 160), 0),
    [columns]
  );

  const resultToDelimited = (delimiter: '\t' | ',') => {
    const cols = result?.columns ?? [];
    const rows = result?.data ?? [];
    const escapeCsv = (value: unknown) => `"${exportText(value).replace(/"/g, '""')}"`;
    const escapeTsv = (value: unknown) => exportText(value).replace(/\t/g, ' ').replace(/\r?\n/g, ' ');
    return [
      cols.join(delimiter),
      ...rows.map(row => cols.map(col => (delimiter === ',' ? escapeCsv(row[col]) : escapeTsv(row[col]))).join(delimiter))
    ].join('\n');
  };

  const handleCopyResult = async () => {
    if (!result?.data?.length) return;
    const ok = await copyText(resultToDelimited('\t'));
    ok ? message.success('查询结果已复制') : message.error('复制失败');
  };

  const handleExportCsv = () => {
    if (!result?.data?.length) return;
    const blob = new Blob(['\ufeff' + resultToDelimited(',')], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `query-result-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };

  const handleCopyDetailField = async (column: string, value: unknown) => {
    await copyValue(column, value);
  };

  const handleCopyDetailRow = async () => {
    if (!detailRow) return;
    const cols = result?.columns ?? [];
    const payload = Object.fromEntries(cols.map(col => [col, detailRow.row[col]]));
    const ok = await copyText(JSON.stringify(payload, null, 2));
    ok ? message.success('整行 JSON 已复制') : message.error('复制失败');
  };

  const renderDetailValue = (column: string, value: unknown) => {
    if (value === null || value === undefined) {
      return <span className="db-detail-null">NULL</span>;
    }
    const formatted = formatDateTime(value, column);
    if (formatted) {
      return (
        <div className="db-detail-text">
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>{formatted}</span>
          <div className="db-detail-raw">{String(value)}</div>
        </div>
      );
    }
    if (typeof value === 'object' || (typeof value === 'string' && /^\s*[\[{]/.test(value))) {
      const raw = typeof value === 'string' ? value : JSON.stringify(value);
      let pretty = raw;
      try {
        pretty = JSON.stringify(JSON.parse(raw), null, 2);
      } catch {
        // keep the raw value when it is not valid JSON
      }
      return <pre className="db-detail-json">{pretty}</pre>;
    }
    return <div className="db-detail-text">{String(value) || <span className="db-detail-null">（空字符串）</span>}</div>;
  };

  const renderResult = () => {
    if (error) {
      return (
        <div style={{ padding: 16 }}>
          <Alert
            type="error"
            showIcon
            message="执行失败"
            description={<span style={{ whiteSpace: 'pre-wrap' }}>{error}</span>}
          />
        </div>
      );
    }

    if (!result) {
      if (running) {
        return (
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 12, padding: 24 }}>
            <Spin />
            <Text type="secondary">正在执行查询…</Text>
          </div>
        );
      }
      return (
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 8, padding: 24 }}>
          <DatabaseOutlined style={{ fontSize: 34, color: '#cbd5e1' }} />
          <Text type="secondary">运行查询后，结果将在这里显示</Text>
          <Text type="secondary" style={{ fontSize: 12 }}>
            表头固定，可横向滚动查看全部列
          </Text>
        </div>
      );
    }

    if (result.columns && result.data) {
      if (result.data.length === 0) {
        return (
          <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 8, padding: 24 }}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="查询成功，但没有返回数据" />
          </div>
        );
      }
      return (
        <Table
          key={resultVersion}
          className="borderless-table fill-table"
          columns={columns}
          dataSource={tableData}
          rowKey="__db_row_key__"
          size="small"
          loading={running}
          tableLayout="fixed"
          onRow={(record) => ({
            onDoubleClick: () =>
              setDetailRow({ row: record, index: Number(record.__db_row_key__) || 0 })
          })}
          pagination={{
            defaultPageSize: DEFAULT_TABLE_PAGE_SIZE,
            showSizeChanger: true,
            pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 20, 50, 100],
            showTotal: total => `共 ${total} 行`
          }}
          scroll={{ x: Math.max(tableScrollWidth, 720), y: 1 }}
        />
      );
    }

    return (
      <div style={{ flex: 1, padding: 16 }}>
        <Alert
          type="success"
          showIcon
          message="执行成功"
          description={
            result.rows_affected !== undefined
              ? `影响的行数：${result.rows_affected}`
              : result.message || '语句已执行'
          }
        />
      </div>
    );
  };

  return (
    <div style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-end', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
        <div>
          <Title level={4} style={{ margin: 0 }}>表数据与查询</Title>
          <Text type="secondary" style={{ fontSize: 12 }}>
            浏览本地 SQLite 数据表并执行查询，点击左侧表名可快速生成查询语句。
          </Text>
        </div>
        <Text type="secondary" style={{ fontSize: 12 }}>
          SQLite · {tables.length} 张表
        </Text>
      </div>

      <div style={{ flex: 1, minHeight: 0, display: 'flex', gap: 12 }}>
        <Card
          style={{
            flex: '0 0 272px',
            width: 272,
            display: 'flex',
            flexDirection: 'column',
            borderRadius: 12,
            border: '1px solid #E5E7EB'
          }}
          styles={{ body: { flex: 1, minHeight: 0, padding: 0, display: 'flex', flexDirection: 'column' } }}
        >
          <div style={{ padding: '12px 12px 10px', borderBottom: '1px solid #F1F5F9', display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <Space size={6}>
                <DatabaseOutlined style={{ color: '#0E7490' }} />
                <Text strong>数据表</Text>
              </Space>
              <Space size={2}>
                <Tag style={{ marginInlineEnd: 0 }}>{visibleTables.length}</Tag>
                <Tooltip title="刷新表列表">
                  <Button type="text" size="small" icon={<ReloadOutlined spin={tablesLoading} />} onClick={fetchTables} />
                </Tooltip>
              </Space>
            </div>
            <Input
              size="small"
              allowClear
              prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
              placeholder="搜索表名或说明"
              value={keyword}
              onChange={e => setKeyword(e.target.value)}
            />
            {internalTableCount > 0 && (
              <Checkbox
                checked={showInternalTables}
                onChange={e => setShowInternalTables(e.target.checked)}
                style={{ fontSize: 12, color: '#64748B' }}
                title="chunks_fts_* 为 SQLite 全文索引的 shadow table，一般无需直接查询"
              >
                显示全文索引内部表 ({internalTableCount})
              </Checkbox>
            )}
          </div>

          <div className="db-table-list">
            {visibleTables.map(table => {
              const active = selectedTable?.name === table.name;
              return (
                <div
                  key={table.name}
                  role="button"
                  tabIndex={0}
                  className={`db-table-item${active ? ' is-active' : ''}`}
                  onClick={() => handleTableClick(table)}
                  onKeyDown={e => {
                    if (e.target !== e.currentTarget) return;
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      handleTableClick(table);
                    }
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                    <Text
                      strong
                      ellipsis
                      style={{
                        flex: 1,
                        minWidth: 0,
                        fontSize: 13,
                        fontFamily: MONO_FONT,
                        color: active ? '#0E7490' : undefined
                      }}
                    >
                      {table.name}
                    </Text>
                    <Tooltip title="查看建表结构">
                      <Button
                        type="text"
                        size="small"
                        className="db-schema-trigger"
                        icon={<ProfileOutlined />}
                        aria-label={`查看 ${table.name} 的建表结构`}
                        onClick={e => {
                          e.stopPropagation();
                          openSchema(table);
                        }}
                      />
                    </Tooltip>
                  </div>
                  <Text
                    type="secondary"
                    ellipsis={{ tooltip: describeTable(table.name) }}
                    style={{ display: 'block', fontSize: 12, marginTop: 1 }}
                  >
                    {describeTable(table.name)}
                  </Text>
                </div>
              );
            })}
            {visibleTables.length === 0 && !tablesLoading && (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的数据表" style={{ marginTop: 32 }} />
            )}
            {visibleTables.length === 0 && tablesLoading && (
              <div style={{ padding: '24px 0', textAlign: 'center' }}>
                <Spin size="small" />
              </div>
            )}
          </div>
        </Card>

        <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', gap: 12 }}>
          <Card
            title={
              <Space size={8}>
                <PlayCircleOutlined style={{ color: '#0E7490' }} />
                <span>SQL 查询</span>
              </Space>
            }
            extra={
              <Space size={8}>
                <Text type="secondary" style={{ fontSize: 12 }}>Ctrl / ⌘ + Enter 运行</Text>
                {selectedTable && (
                  <Button size="small" icon={<ProfileOutlined />} onClick={() => openSchema(selectedTable)}>
                    表结构
                  </Button>
                )}
              </Space>
            }
            style={{ flex: 'none', borderRadius: 12, border: '1px solid #E5E7EB' }}
            styles={{ body: { padding: 12 } }}
          >
            <Input.TextArea
              value={query}
              onChange={e => setQuery(e.target.value)}
              onKeyDown={e => {
                if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                  e.preventDefault();
                  handleRunQuery();
                }
              }}
              rows={4}
              spellCheck={false}
              placeholder="输入 SQL 语句，例如：SELECT * FROM documents LIMIT 20;"
              style={{ fontFamily: MONO_FONT, fontSize: 13, resize: 'none' }}
            />
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginTop: 10 }}>
              <Space size={6}>
                {selectedTable ? (
                  <Tag variant="filled" color="cyan" style={{ marginInlineEnd: 0, fontFamily: MONO_FONT, fontSize: 12 }}>
                    当前表：{selectedTable.name}
                  </Tag>
                ) : (
                  <Text type="secondary" style={{ fontSize: 12 }}>从左侧选择表可自动生成查询语句</Text>
                )}
              </Space>
              <Space size={8}>
                <Button
                  size="small"
                  icon={<ClearOutlined />}
                  onClick={() => {
                    setQuery('');
                    setResult(null);
                    setError(null);
                    setElapsed(null);
                  }}
                >
                  清空
                </Button>
                <Button
                  size="small"
                  type="primary"
                  icon={<PlayCircleOutlined />}
                  loading={running}
                  onClick={handleRunQuery}
                  style={{ background: '#0E7490', borderRadius: 99 }}
                >
                  运行查询
                </Button>
              </Space>
            </div>
          </Card>

          <Card
            title={
              <Space size={8} wrap>
                <Space size={6}>
                  <TableOutlined style={{ color: '#0E7490' }} />
                  <span>查询结果</span>
                  <Tooltip title="双击任意行查看完整字段，可逐字段或整行复制">
                    <InfoCircleOutlined style={{ color: '#94a3b8', fontSize: 13, cursor: 'help' }} />
                  </Tooltip>
                </Space>
                {result?.columns && (
                  <Tag variant="filled" style={{ marginInlineEnd: 0 }}>
                    {rowCount} 行 × {columnCount} 列
                  </Tag>
                )}
                {elapsed !== null && result && (
                  <Tag variant="filled" icon={<ClockCircleOutlined />} style={{ marginInlineEnd: 0 }}>
                    {Math.max(1, Math.round(elapsed))} ms
                  </Tag>
                )}
              </Space>
            }
            extra={
              result?.data?.length ? (
                <Space size={2}>
                  <Tooltip title="复制结果（TSV）">
                    <Button type="text" size="small" icon={<CopyOutlined />} onClick={handleCopyResult} />
                  </Tooltip>
                  <Tooltip title="导出 CSV">
                    <Button type="text" size="small" icon={<DownloadOutlined />} onClick={handleExportCsv} />
                  </Tooltip>
                </Space>
              ) : null
            }
            style={{
              flex: 1,
              minHeight: 220,
              display: 'flex',
              flexDirection: 'column',
              borderRadius: 12,
              border: '1px solid #E5E7EB'
            }}
            styles={{
              body: {
                flex: 1,
                minHeight: 0,
                padding: 0,
                display: 'flex',
                flexDirection: 'column',
                overflow: 'hidden'
              }
            }}
          >
            {renderResult()}
          </Card>
        </div>
      </div>

      <Modal
        open={Boolean(schemaTable)}
        onCancel={() => setSchemaTable(null)}
        width={860}
        title={
          <Space size={8}>
            <ProfileOutlined style={{ color: '#0E7490' }} />
            <span>表结构</span>
            {schemaTable && (
              <Tag variant="filled" color="cyan" style={{ marginInlineEnd: 0, fontFamily: MONO_FONT }}>
                {schemaTable.name}
              </Tag>
            )}
          </Space>
        }
        footer={
          <Space size={8}>
            <Button icon={schemaCopied ? <CheckOutlined /> : <CopyOutlined />} onClick={handleCopySchema}>
              {schemaCopied ? '已复制' : '复制 DDL'}
            </Button>
            <Button type="primary" onClick={() => setSchemaTable(null)} style={{ background: '#0E7490' }}>
              关闭
            </Button>
          </Space>
        }
      >
        {schemaTable && (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Text type="secondary" style={{ fontSize: 13 }}>{describeTable(schemaTable.name)}</Text>
            <pre className="db-schema-code">{schemaTable.schema || '-- 该表没有可用的建表语句'}</pre>
            <Text type="secondary" style={{ fontSize: 12 }}>来源：sqlite_master.sql · 表结构只读</Text>
          </Space>
        )}
      </Modal>

      <Drawer
        open={Boolean(detailRow)}
        onClose={() => setDetailRow(null)}
        size={720}
        title={
          <Space size={8}>
            <EyeOutlined style={{ color: '#0E7490' }} />
            <span>行详情</span>
            {detailRow && (
              <Tag variant="filled" style={{ marginInlineEnd: 0 }}>
                第 {detailRow.index + 1} / {rowCount} 行
              </Tag>
            )}
          </Space>
        }
        extra={
          <Button icon={<CopyOutlined />} onClick={handleCopyDetailRow}>
            复制整行 JSON
          </Button>
        }
      >
        {detailRow && result?.columns && (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            {result.columns.map(column => (
              <div className="db-detail-field" key={column}>
                <div className="db-detail-field-head">
                  <Text code style={{ fontSize: 12 }}>{column}</Text>
                  <Tooltip title="复制该字段值">
                    <Button
                      type="text"
                      size="small"
                      icon={<CopyOutlined />}
                      aria-label={`复制 ${column} 的值`}
                      onClick={() => handleCopyDetailField(column, detailRow.row[column])}
                    />
                  </Tooltip>
                </div>
                {renderDetailValue(column, detailRow.row[column])}
              </div>
            ))}
          </Space>
        )}
      </Drawer>
    </div>
  );
}
