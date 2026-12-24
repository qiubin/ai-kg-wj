import { ArrowLeftOutlined, EditOutlined, EyeOutlined, LinkOutlined } from '@ant-design/icons';
import { Button, Segmented, Space, Spin, Tooltip, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../../utils/tablePagination';
import {
  getTemplateClosure,
  type DictBindingRow,
  type TemplateClosureClass,
  type TemplateClosurePreview,
} from '../../../api/knowledge';
import { tableDetailColumn } from '../../../components/TableDetails';
import { SeqTable } from '../../../components/SeqTable';
import { countModelRelations, stripModelSuffix, type PageModel, type PropertyItem } from './modelUtils';
import { TemplatePreviewChart } from './TemplatePreviewChart';

interface TemplateDetailViewProps {
  selectedTemplate: any;
  pageModel: PageModel | null;
  groupBreadcrumb: string;
  dictBinding?: DictBindingRow;
  previewOpen: boolean;
  onTogglePreview: () => void;
  onBack: () => void;
  onEditBasic: () => void;
  onEditFullNode: () => void;
  onEditItem: (idx: number, propType: 'property' | 'relation') => void;
}

const SYNC_MODE_LABEL: Record<string, { label: string; dot: string }> = {
  strict: { label: '强锚定 DICT_ID', dot: 'tpl-dot-err' },
  best_effort: { label: '有码写 DICT_ID', dot: 'tpl-dot-ok' },
  local_alias: { label: '回写别名表', dot: 'tpl-dot-info' },
  none: { label: '不写 DICT_ID', dot: 'tpl-dot-muted' },
};

const FIELD_TYPE_LABELS: Record<string, string> = {
  string: '文本',
  textarea: '多行文本',
  select: '下拉单选',
  number: '数字',
  integer: '整数',
  boolean: '布尔',
};

type IndexedRow = PropertyItem & { __idx: number; __key: string };

export function TemplateDetailView({
  selectedTemplate,
  pageModel,
  groupBreadcrumb,
  dictBinding,
  previewOpen,
  onTogglePreview,
  onBack,
  onEditBasic,
  onEditFullNode,
  onEditItem,
}: TemplateDetailViewProps) {
  const [viewMode, setViewMode] = useState<'schema' | 'closure'>('schema');
  const [closure, setClosure] = useState<TemplateClosurePreview | null>(null);
  const [closureLoading, setClosureLoading] = useState(false);

  useEffect(() => {
    if (!selectedTemplate?.id) {
      setClosure(null);
      return;
    }
    let cancelled = false;
    setClosureLoading(true);
    getTemplateClosure(selectedTemplate.id)
      .then((res) => { if (!cancelled) setClosure(res); })
      .catch(() => { if (!cancelled) setClosure(null); })
      .finally(() => { if (!cancelled) setClosureLoading(false); });
    return () => { cancelled = true; };
  }, [selectedTemplate?.id, selectedTemplate?.updated_at]);

  const propRows: IndexedRow[] = (pageModel?.properties || []).map((p, idx) => ({
    ...p,
    __idx: idx,
    __key: `${p.code}_${idx}`,
  }));
  const relRows: IndexedRow[] = (pageModel?.relations || []).map((r, idx) => ({
    ...r,
    __idx: idx,
    __key: `${r.code}__${r.targetClassCode || ''}__${idx}`,
  }));
  const { relatedClassCount, relationCount } = countModelRelations(relRows);

  return (
    <div className="tpl-main" style={{ minHeight: 'calc(100vh - 32px)' }}>
      <div className="tpl-main-header">
        <div>
          <div className="tpl-main-title-row">
            <Button type="text" size="small" icon={<ArrowLeftOutlined />} onClick={onBack} style={{ paddingInline: 6 }}>
              {groupBreadcrumb}
            </Button>
            <span style={{ color: '#cbd5e1' }}>/</span>
            <h2 className="tpl-main-title">{stripModelSuffix(selectedTemplate.name)}</h2>
            <span className="tpl-pill tpl-pill-teal">{pageModel?.code}</span>
          </div>
          <div className="tpl-meta-row" style={{ paddingLeft: 6 }}>
            {pageModel?.parentName && <span>上级类：{pageModel.parentName}</span>}
            <Link
              to={dictBinding?.category ? `/dict/bindings?category=${encodeURIComponent(dictBinding.category)}` : '/dict/bindings'}
              style={{ color: '#0e7490' }}
            >
              <span className="tpl-meta-item">
                <LinkOutlined style={{ fontSize: 12 }} />
                {dictBinding && dictBinding.enabled
                  ? `${dictBinding.category_label || dictBinding.dict_name || dictBinding.dict_code}（${dictBinding.terms.toLocaleString()} 词条）`
                  : '未绑定字典（不挂码）'}
              </span>
            </Link>
            {pageModel?.remark && <span>备注：{pageModel.remark}</span>}
          </div>
        </div>

        <Space size={8} wrap>
          <Button icon={<EyeOutlined />} onClick={onTogglePreview}>
            {previewOpen ? '收起图形' : '图形预览'}
          </Button>
          <Button onClick={onEditBasic}>基本信息</Button>
          <Button type="primary" icon={<EditOutlined />} onClick={onEditFullNode}>
            编辑结构与提示词
          </Button>
        </Space>
      </div>

      <div className="tpl-toolbar">
        <Segmented
          value={viewMode}
          onChange={(v) => setViewMode(v as 'schema' | 'closure')}
          options={[
            { value: 'schema', label: `实体与关系（${propRows.length} 属性 / ${relatedClassCount} 关联实体类型 / ${relationCount} 关系）` },
            {
              value: 'closure',
              label: `关联范围${closure ? `（${closure.class_count} 类 / ${closure.relation_count} 关系）` : ''}`,
            },
          ]}
        />
        {viewMode === 'closure' && closure && (
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            以此实体类型为入口抽取时，沿关系自动展开的全部关联实体类型与字典覆盖状态
          </Typography.Text>
        )}
      </div>

      <div className="tpl-table-wrap" style={{ paddingTop: 4 }}>
        {previewOpen && (
          <TemplatePreviewChart
            selectedTemplate={selectedTemplate}
            pageModel={pageModel}
            onEditFullNode={onEditFullNode}
            onEditItem={onEditItem}
          />
        )}

        {viewMode === 'schema' ? (
          <Space direction="vertical" size={20} style={{ width: '100%' }}>
            <div>
              <div style={{ fontSize: 13.5, fontWeight: 600, color: '#334155', marginBottom: 8 }}>
                实体属性（{propRows.length}）
              </div>
              <SeqTable<IndexedRow>
                className="borderless-table"
                size="small"
                rowKey="__key"
                pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
                dataSource={propRows}
                columns={[
                  { title: '序', dataIndex: 'order', width: 56, align: 'center' as const, render: (v: number) => v || '—' },
                  { title: '属性名称', dataIndex: 'name', width: 200 },
                  {
                    title: '字段编码',
                    dataIndex: 'code',
                    width: 220,
                    render: (v: string) => <span className="tpl-code">{v}</span>,
                  },
                  {
                    title: '类型',
                    dataIndex: 'field_type',
                    width: 110,
                    render: (v: string) => FIELD_TYPE_LABELS[v] || v || '文本',
                  },
                  {
                    title: '质量分口径',
                    dataIndex: 'required',
                    width: 120,
                    render: (v?: boolean) => (
                      <Tooltip title={v === false ? '治理/可选字段，不计入内容质量分分母' : '计入节点内容质量分分母'}>
                        <span className="tpl-meta-item" style={{ fontSize: 12.5, color: v === false ? '#94a3b8' : '#334155' }}>
                          <span className={`tpl-dot ${v === false ? 'tpl-dot-muted' : 'tpl-dot-info'}`} />
                          {v === false ? '可选' : '必填'}
                        </span>
                      </Tooltip>
                    ),
                  },
                  {
                    title: '操作',
                    width: 80,
                    align: 'right' as const,
                    render: (_: unknown, row) => (
                      <Button type="link" size="small" onClick={() => onEditItem(row.__idx, 'property')}>编辑</Button>
                    ),
                  },
                ]}
                locale={{ emptyText: <Typography.Text type="secondary">该实体类型未声明属性</Typography.Text> }}
              />
            </div>

            <div>
              <div style={{ fontSize: 13.5, fontWeight: 600, color: '#334155', marginBottom: 8 }}>
                三元组（起点为 {pageModel?.code}，共 {relRows.length} 条）
              </div>
              <SeqTable<IndexedRow>
                className="borderless-table"
                size="small"
                rowKey="__key"
                pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
                dataSource={relRows}
                columns={[
                  { title: '起始实体', render: () => stripModelSuffix(selectedTemplate.name) },
                  { title: '关系', dataIndex: 'name', width: 150 },
                  {
                    title: '关系编码',
                    dataIndex: 'code',
                    width: 260,
                    render: (v: string) => <span className="tpl-code">{v}</span>,
                  },
                  {
                    title: '目标实体',
                    dataIndex: 'targetClassCode',
                    width: 170,
                    render: (v: string) => v ? <span className="tpl-pill">{v}</span> : <span style={{ color: '#94a3b8' }}>不限</span>,
                  },
                  {
                    title: '关系属性',
                    width: 85,
                    align: 'right' as const,
                    render: (_: unknown, r) => (
                      <span style={{ color: '#64748b' }}>{r.rel_properties?.length || '—'}</span>
                    ),
                  },
                  tableDetailColumn<IndexedRow>({
                    label: '属性明细',
                    title: row => `关系属性 · ${row.name}`,
                    available: row => Boolean(row.rel_properties?.length),
                    content: row => (
                      <Space wrap size={[8, 6]}>
                        {row.rel_properties?.map((p, i) => (
                          <span key={i} className="tpl-pill">{p.name}（{p.code}）</span>
                        ))}
                      </Space>
                    ),
                  }),
                  {
                    title: '操作',
                    width: 80,
                    align: 'right' as const,
                    render: (_: unknown, row) => (
                      <Button type="link" size="small" onClick={() => onEditItem(row.__idx, 'relation')}>编辑</Button>
                    ),
                  },
                ]}
                locale={{ emptyText: <Typography.Text type="secondary">该实体类型暂无三元组</Typography.Text> }}
              />
            </div>
          </Space>
        ) : closureLoading ? (
          <div style={{ padding: 48, textAlign: 'center' }}><Spin /></div>
        ) : closure ? (
          <SeqTable<TemplateClosureClass>
            className="borderless-table"
            size="small"
            rowKey="class_code"
            pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
            dataSource={closure.classes}
            columns={[
              {
                title: '实体类型',
                render: (_: unknown, r) => (
                  <div>
                    <Space size={8}>
                      <span style={{ fontWeight: 500, color: '#0f172a' }}>{r.class_name}</span>
                      {r.is_root && <span className="tpl-pill tpl-pill-gold">入口根类</span>}
                    </Space>
                    <div className="tpl-code">{r.class_code}</div>
                  </div>
                ),
              },
              { title: '属性数', dataIndex: 'property_count', width: 85, align: 'right' as const },
              {
                title: '字典绑定',
                width: 240,
                render: (_: unknown, r) => {
                  if (r.source_kind === 'local_dict') {
                    return <span className="tpl-meta-item"><span className="tpl-dot tpl-dot-info" />本地检查所见词典</span>;
                  }
                  if (r.dict_code) {
                    return (
                      <span className="tpl-meta-item">
                        <span className={`tpl-dot ${r.terms > 0 ? 'tpl-dot-ok' : 'tpl-dot-warn'}`} />
                        {r.dict_name || r.dict_code}
                      </span>
                    );
                  }
                  return <span style={{ color: '#94a3b8' }}>不挂码</span>;
                },
              },
              {
                title: '镜像词条',
                dataIndex: 'terms',
                width: 110,
                align: 'right' as const,
                render: (v: number, r) =>
                  !r.category ? <span style={{ color: '#94a3b8' }}>—</span>
                    : v > 0 ? <span style={{ fontVariantNumeric: 'tabular-nums' }}>{v.toLocaleString()}</span>
                      : <span style={{ color: '#d97706' }}>0（待导入）</span>,
              },
              {
                title: '业务同步',
                dataIndex: 'sync_mode',
                width: 145,
                render: (mode: string) => {
                  const meta = SYNC_MODE_LABEL[mode] || SYNC_MODE_LABEL.none;
                  return (
                    <span className="tpl-meta-item" style={{ fontSize: 12.5, color: '#475569' }}>
                      <span className={`tpl-dot ${meta.dot}`} />
                      {meta.label}
                    </span>
                  );
                },
              },
            ]}
          />
        ) : (
          <Typography.Text type="secondary">暂无闭包数据</Typography.Text>
        )}
      </div>
    </div>
  );
}
