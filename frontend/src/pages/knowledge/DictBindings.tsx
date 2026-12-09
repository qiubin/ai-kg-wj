import {
  CloudDownloadOutlined,
  DatabaseOutlined,
  LinkOutlined,
  PlusOutlined,
  ReloadOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import {
  AutoComplete,
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';
import { SeqTable } from '../../components/SeqTable';
import { api } from '../../api/client';
import {
  deleteDictBinding,
  listDictBindings,
  saveDictBinding,
  updateDictCategory,
  type DictBindingCategory,
  type DictBindingRow,
  type DictBindingsPayload,
  type DictIdentity,
} from '../../api/knowledge';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { CategoryTermSearch, DictManager } from '../settings/DictManager';

/**
 * 字典绑定：全宽主列表 + 弹窗查看/维护词条（无 Tab、无次级左侧栏）。
 * - 列表仅展示当前图谱元模型真实存在的类（以及用户自建行），不展示 V3 历史别名；
 * - 点击「词条」/词条数或携带 ?category=xxx 跳转时，以弹窗形式查看词条、刷新镜像或更换字典。
 */

const SOURCE_KIND_META: Record<string, { label: string; pill: string }> = {
  oracle_dict: { label: '业务码表', pill: 'tpl-pill' },
  oracle_knowledge: { label: '业务知识表', pill: 'tpl-pill tpl-pill-teal' },
  local_dict: { label: '本地词典', pill: 'tpl-pill tpl-pill-teal' },
  unconfigured: { label: '未配置', pill: 'tpl-pill tpl-pill-warn' },
};

const SYNC_MODE_META: Record<string, { label: string; dot: string; tip: string }> = {
  strict: {
    label: '强锚定写 DICT_ID',
    dot: 'tpl-dot-err',
    tip: '同步业务库时必须查到有效 DICT_ID，缺码或查无此码会阻断同步',
  },
  best_effort: {
    label: '有码写 DICT_ID',
    dot: 'tpl-dot-ok',
    tip: '同步业务库时，只要节点挂上了 dict_term_code 就按绑定表查回并写入 DICT_ID / DICT_NAME',
  },
  local_alias: {
    label: '回写别名表',
    dot: 'tpl-dot-info',
    tip: '本地检查所见词典：不写 neo4j_node.DICT_ID，同步 commit 后自动将别名回写 K_DICT_MAPPING_WORDS',
  },
  none: {
    label: '不写 DICT_ID',
    dot: 'tpl-dot-muted',
    tip: '未启用或未配置业务字典源，同步时不写 DICT_ID',
  },
};

function formatTime(value?: string): string {
  if (!value) return '—';
  return value.replace('T', ' ').replace('Z', '').slice(0, 16);
}

function extractErrDetail(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
  return detail || fallback;
}

interface ClassBindingFormValues {
  class_code: string;
  category: string;
  enabled: boolean;
}

interface CategoryIdentityFormValues {
  dict_code?: string;
}

export function DictBindings() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [payload, setPayload] = useState<DictBindingsPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [browseOpen, setBrowseOpen] = useState(false);
  const [saving, setSaving] = useState(false);

  // 词条弹窗对应的 category（支持 URL ?category=xxx 自动打开）
  const [termModalCategoryCode, setTermModalCategoryCode] = useState<string>(() => searchParams.get('category') || '');
  const [keyword, setKeyword] = useState('');
  const [categoryFilter, setCategoryFilter] = useState<string | undefined>(undefined);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE);

  // Layer B：新增 / 编辑类绑定弹窗
  const [editingClass, setEditingClass] = useState<{ mode: 'create' | 'edit'; row?: DictBindingRow } | null>(null);
  const [classForm] = Form.useForm<ClassBindingFormValues>();
  const watchedCategory = Form.useWatch('category', classForm);

  // Layer A：更换整本字典身份弹窗
  const [editingCategory, setEditingCategory] = useState<DictBindingCategory | null>(null);
  const [categoryForm] = Form.useForm<CategoryIdentityFormValues>();

  // 业务库导入进度
  const [importingCode, setImportingCode] = useState<string | null>(null);
  const [importingAll, setImportingAll] = useState(false);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      setPayload(await listDictBindings());
    } catch {
      message.error('字典绑定加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  // 同步外部 URL ?category=xxx 变化（如从图谱模板直达或重新点左侧菜单）
  const urlCategory = searchParams.get('category') || '';
  useEffect(() => {
    setTermModalCategoryCode(urlCategory);
  }, [urlCategory]);

  // 仅保留当前图谱元模型中真实存在的类（以及用户自建行），屏蔽内置 V3 历史别名
  const graphRows = useMemo(
    () => (payload?.bindings ?? []).filter((r) => r.in_graph || r.source === 'user'),
    [payload],
  );
  const categories = payload?.categories ?? [];
  const unbound = payload?.unbound ?? [];
  const stats = payload?.stats;
  const categoryLabels = payload?.options?.category_labels ?? {};

  const categoryByCode = useMemo(
    () => Object.fromEntries(categories.map((c) => [c.category, c])),
    [categories],
  );

  // URL 传入不存在的 category 时自动清理
  useEffect(() => {
    if (payload && termModalCategoryCode && !categoryByCode[termModalCategoryCode]) {
      setTermModalCategoryCode('');
      if (searchParams.has('category')) setSearchParams({}, { replace: true });
    }
  }, [payload, termModalCategoryCode, categoryByCode, searchParams, setSearchParams]);

  const openTermsModal = (catCode: string) => {
    setTermModalCategoryCode(catCode);
    setSearchParams({ category: catCode }, { replace: true });
  };

  const closeTermsModal = () => {
    setTermModalCategoryCode('');
    if (searchParams.has('category')) {
      setSearchParams({}, { replace: true });
    }
  };

  const dictDisplayName = useCallback(
    (category: string, fallback?: string) => categoryLabels[category] || fallback || category,
    [categoryLabels],
  );

  const activeTermCategory = termModalCategoryCode ? categoryByCode[termModalCategoryCode] || null : null;

  const identityOf = useCallback(
    (dictCode: string): DictIdentity | undefined =>
      (payload?.options.identities ?? []).find((item) => item.dict_code === dictCode),
    [payload],
  );

  const filteredRows = useMemo(() => {
    const q = keyword.trim().toLowerCase();
    return graphRows.filter((row) => {
      if (categoryFilter && row.category !== categoryFilter) return false;
      if (!q) return true;
      const dictLabel = dictDisplayName(row.category, row.dict_name || row.dict_code).toLowerCase();
      return (
        row.class_code.toLowerCase().includes(q) ||
        row.class_name.toLowerCase().includes(q) ||
        row.dict_code.toLowerCase().includes(q) ||
        row.dict_table.toLowerCase().includes(q) ||
        dictLabel.includes(q)
      );
    });
  }, [graphRows, categoryFilter, keyword, dictDisplayName]);

  const categoryFilterOptions = useMemo(() => {
    const usedCats = Array.from(new Set(graphRows.map((r) => r.category)));
    return usedCats.map((c) => ({ value: c, label: dictDisplayName(c) }));
  }, [graphRows, dictDisplayName]);

  const previewCategoryInfo = useMemo(() => {
    const cat = String(watchedCategory || '').trim();
    if (!cat) return null;
    const existing = categoryByCode[cat];
    if (existing) {
      return {
        label: dictDisplayName(cat, existing.dict_name || existing.dict_code),
        table: existing.display_table || existing.dict_table || '本地权威词典',
        dict_code: existing.dict_code,
      };
    }
    const matched = (payload?.options.identities ?? []).find((i) => i.category === cat);
    if (matched) {
      return {
        label: dictDisplayName(cat, matched.dict_name || matched.dict_code),
        table: matched.type_filter ? `${matched.dict_table} (TYPE=${matched.type_filter})` : matched.dict_table,
        dict_code: matched.dict_code,
      };
    }
    return null;
  }, [watchedCategory, categoryByCode, payload?.options.identities, dictDisplayName]);

  const affectedGraphClassesForEdit = useMemo(() => {
    if (!editingCategory) return [];
    return graphRows
      .filter((r) => r.category === editingCategory.category)
      .map((r) => (r.class_name ? `${r.class_name}（${r.class_code}）` : r.class_code));
  }, [editingCategory, graphRows]);

  // ── Layer B：类绑定操作 ─────────────────────────────────────────────────

  const openCreateClass = (classCode = '') => {
    classForm.resetFields();
    classForm.setFieldsValue({ class_code: classCode, category: undefined, enabled: true });
    setEditingClass({ mode: 'create' });
  };

  const openEditClass = (row: DictBindingRow) => {
    classForm.resetFields();
    classForm.setFieldsValue({
      class_code: row.class_code,
      category: row.category,
      enabled: row.enabled,
    });
    setEditingClass({ mode: 'edit', row });
  };

  const submitClassBinding = async () => {
    try {
      const values = await classForm.validateFields();
      setSaving(true);
      const saved = await saveDictBinding(values.class_code.trim(), {
        category: values.category.trim(),
        enabled: values.enabled,
      });
      message.success(`已保存「${saved.class_code}」→ ${dictDisplayName(saved.category)}`);
      setEditingClass(null);
      await reload();
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(extractErrDetail(err, '保存失败'));
    } finally {
      setSaving(false);
    }
  };

  const toggleEnabled = async (row: DictBindingRow, enabled: boolean) => {
    try {
      await saveDictBinding(row.class_code, { category: row.category, enabled });
      await reload();
    } catch (err) {
      message.error(extractErrDetail(err, '更新失败'));
    }
  };

  const removeBinding = async (row: DictBindingRow) => {
    try {
      await deleteDictBinding(row.class_code);
      message.success(`已删除「${row.class_code}」的绑定`);
      await reload();
    } catch (err) {
      message.error(extractErrDetail(err, '删除失败'));
    }
  };

  // ── Layer A：更换字典身份 & 业务导入 ────────────────────────────────────

  const openEditCategory = (cat: DictBindingCategory) => {
    categoryForm.resetFields();
    categoryForm.setFieldsValue({ dict_code: cat.dict_code || '' });
    setEditingCategory(cat);
  };

  const submitCategoryIdentity = async () => {
    if (!editingCategory) return;
    try {
      const values = await categoryForm.validateFields();
      const dictCode = String(values.dict_code || '').trim();
      const identity = identityOf(dictCode);
      setSaving(true);
      await updateDictCategory(editingCategory.category, {
        dict_code: dictCode,
        dict_table: identity?.dict_table || '',
        dict_name: identity?.dict_name || '',
        dict_seq: identity?.dict_seq || '',
      });
      message.success(`已更新「${dictDisplayName(editingCategory.category)}」的字典源`);
      setEditingCategory(null);
      await reload();
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(extractErrDetail(err, '保存失败'));
    } finally {
      setSaving(false);
    }
  };

  const importSource = async (sourceCode: string, label: string) => {
    setImportingCode(sourceCode);
    try {
      const res = await api.post('/dict/import-oracle', null, { params: { dict_code: sourceCode } });
      message.success(
        `「${label}」导入完成：拉取 ${res.data.pulled}，新增 ${res.data.inserted}，更新 ${res.data.updated}`,
      );
      await reload();
    } catch (err) {
      message.error(`「${label}」导入失败：${extractErrDetail(err, '未知错误')}`);
    } finally {
      setImportingCode(null);
    }
  };

  const importAllSources = async () => {
    const sources = payload?.options?.sources ?? [];
    if (!sources.length) return;
    setImportingAll(true);
    let failed = 0;
    for (const src of sources) {
      try {
        setImportingCode(src.code);
        await api.post('/dict/import-oracle', null, { params: { dict_code: src.code } });
      } catch (err) {
        failed += 1;
        message.error(`「${src.label}」导入失败：${extractErrDetail(err, '未知错误')}`);
      }
    }
    setImportingCode(null);
    setImportingAll(false);
    await reload();
    if (failed === 0) {
      message.success('全部业务字典导入完成');
    } else {
      message.warning(`导入完成，其中 ${failed} 个源失败`);
    }
  };

  // ── 表格列定义 ──────────────────────────────────────────────────────────

  const columns = [
    {
      title: '图谱类',
      dataIndex: 'class_code',
      render: (_: unknown, row: DictBindingRow) => (
        <div>
          <div style={{ fontWeight: 500, color: '#0f172a' }}>{row.class_name || row.class_code}</div>
          <div className="tpl-code" style={{ marginTop: 2 }}>{row.class_code}</div>
        </div>
      ),
    },
    {
      title: '挂接字典',
      width: 280,
      render: (_: unknown, row: DictBindingRow) => {
        const cat = categoryByCode[row.category];
        const isLocal = row.source_kind === 'local_dict';
        const dotClass = !row.enabled
          ? 'tpl-dot-muted'
          : isLocal
            ? 'tpl-dot-info'
            : row.terms > 0
              ? 'tpl-dot-ok'
              : 'tpl-dot-warn';
        const title = dictDisplayName(row.category, row.dict_name || row.dict_code || '未配置');
        const tableSub = isLocal
          ? 'ExamBasisDict · 本地维护'
          : (cat?.display_table || row.dict_table || '未配置业务源');
        return (
          <div>
            <div className="tpl-meta-item" style={{ color: '#0f172a', fontSize: 13.5, fontWeight: 500 }}>
              <span className={`tpl-dot ${dotClass}`} />
              <span>{title}</span>
            </div>
            <div className="tpl-code" style={{ marginTop: 2 }}>{tableSub}</div>
          </div>
        );
      },
    },
    {
      title: '词条数',
      dataIndex: 'terms',
      width: 110,
      align: 'right' as const,
      render: (value: number, row: DictBindingRow) => (
        <Button
          type="link"
          size="small"
          style={{
            padding: 0,
            fontVariantNumeric: 'tabular-nums',
            color: value > 0 ? '#0e7490' : '#d97706',
          }}
          onClick={() => openTermsModal(row.category)}
        >
          {value.toLocaleString()}
        </Button>
      ),
    },
    {
      title: '业务库同步',
      dataIndex: 'sync_mode',
      width: 175,
      render: (mode: string) => {
        const meta = SYNC_MODE_META[mode || 'none'] || SYNC_MODE_META.none;
        return (
          <Tooltip title={meta.tip}>
            <span className="tpl-meta-item" style={{ fontSize: 13, color: '#475569' }}>
              <span className={`tpl-dot ${meta.dot}`} />
              <span>{meta.label}</span>
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: '启用',
      width: 76,
      align: 'center' as const,
      render: (_: unknown, row: DictBindingRow) => (
        <Switch size="small" checked={row.enabled} onChange={(checked) => void toggleEnabled(row, checked)} />
      ),
    },
    {
      title: '操作',
      width: 240,
      align: 'right' as const,
      render: (_: unknown, row: DictBindingRow) => {
        const cat = categoryByCode[row.category];
        const sourceCode = cat?.oracle_source_code;
        const label = dictDisplayName(row.category);
        return (
          <Space size={2}>
            <Button type="link" size="small" onClick={() => openTermsModal(row.category)}>
              {cat?.editable ? '维护词条' : '词条'}
            </Button>
            {sourceCode && (
              <Button
                type="link"
                size="small"
                loading={importingCode === sourceCode}
                disabled={importingAll && importingCode !== sourceCode}
                onClick={() => void importSource(sourceCode, label)}
              >
                导入
              </Button>
            )}
            <Button type="link" size="small" onClick={() => openEditClass(row)}>
              编辑
            </Button>
            {row.source === 'user' && (
              <Popconfirm
                title={`删除「${row.class_code}」的绑定？`}
                description="删除后该类不再挂码（内置绑定仅支持停用）"
                okText="删除"
                okType="danger"
                cancelText="取消"
                onConfirm={() => void removeBinding(row)}
              >
                <Button type="link" size="small" danger>删除</Button>
              </Popconfirm>
            )}
          </Space>
        );
      },
    },
  ];

  const activeTermLabel = activeTermCategory
    ? dictDisplayName(activeTermCategory.category, activeTermCategory.dict_name || activeTermCategory.dict_code)
    : '';
  const activeKindMeta = activeTermCategory
    ? (SOURCE_KIND_META[activeTermCategory.source_kind || 'unconfigured'] || SOURCE_KIND_META.unconfigured)
    : SOURCE_KIND_META.unconfigured;
  const activeBoundRows = activeTermCategory
    ? graphRows.filter((r) => r.category === activeTermCategory.category)
    : [];

  return (
    <>
      <Modal title="业务词条" open={browseOpen} width="min(1200px, 96vw)" footer={null}
        onCancel={() => setBrowseOpen(false)} destroyOnHidden>
        <DictManager onImported={() => void reload()} />
      </Modal>
      <div className="tpl-main">
        <div className="tpl-main-header">
          <div>
            <h2 className="tpl-main-title">字典绑定</h2>
            <div className="tpl-meta-row">
              <span>已绑定 {stats?.bound_classes ?? graphRows.length} 类</span>
              <span>已启用 {stats?.enabled_bound_classes ?? graphRows.filter((r) => r.enabled).length} 类</span>
              <span>未绑定 {stats?.unbound_classes ?? unbound.length} 类</span>
              <span>镜像 {(stats?.terms ?? 0).toLocaleString()} 词条</span>
            </div>
          </div>

          <Space size={8} wrap>
            <Button icon={<DatabaseOutlined />} onClick={() => setBrowseOpen(true)}>浏览业务词条</Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void reload()}>
              刷新
            </Button>
            <Button
              icon={<CloudDownloadOutlined />}
              loading={importingAll}
              onClick={() => void importAllSources()}
            >
              全量导入
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreateClass()}>
              新增绑定
            </Button>
          </Space>
        </div>

        <div className="tpl-toolbar">
          <Space size={10} wrap>
            <Input.Search
              allowClear
              placeholder="搜索图谱类、类编码或字典"
              value={keyword}
              onChange={(e) => {
                setKeyword(e.target.value);
                setPage(1);
              }}
              onSearch={(value) => {
                setKeyword(value);
                setPage(1);
              }}
              style={{ width: 280 }}
            />
            <Select
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="按字典筛选"
              style={{ width: 180 }}
              value={categoryFilter}
              onChange={(value) => {
                setCategoryFilter(value);
                setPage(1);
              }}
              options={categoryFilterOptions}
            />
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            共 {filteredRows.length} 条绑定（点击「词条」弹窗查看词条数据）
          </Typography.Text>
        </div>

        <div className="tpl-table-wrap">
          <SeqTable<DictBindingRow>
            className="borderless-table"
            size="middle"
            rowKey="class_code"
            loading={loading}
            dataSource={filteredRows}
            columns={columns}
            pagination={{
              current: Math.min(page, Math.max(1, Math.ceil(filteredRows.length / pageSize))),
              pageSize,
              showSizeChanger: true,
              hideOnSinglePage: filteredRows.length <= DEFAULT_TABLE_PAGE_SIZE,
              onChange: (nextPage, nextSize) => {
                setPage(nextSize === pageSize ? nextPage : 1);
                setPageSize(nextSize);
              },
            }}
            onRow={(row) => ({ onDoubleClick: () => openTermsModal(row.category), style: { cursor: 'pointer' } })}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无匹配的字典绑定" /> }}
          />

          {unbound.length > 0 && (
            <div style={{ marginTop: 20, paddingTop: 16, borderTop: '1px solid #f1f5f9' }}>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 10, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 13.5, fontWeight: 600, color: '#334155' }}>
                  未绑定的图谱类（{unbound.length}）
                </span>
                <span style={{ fontSize: 12, color: '#94a3b8' }}>
                  自由文本类（治疗方案、评估表单等）无需标准字典可保持未绑定；需要挂码点击快速绑定
                </span>
              </div>
              <Space wrap size={[8, 8]}>
                {unbound.map((item) => (
                  <Button
                    key={item.class_code}
                    size="small"
                    icon={<LinkOutlined />}
                    onClick={() => openCreateClass(item.class_code)}
                  >
                    {item.class_name ? `${item.class_name}（${item.class_code}）` : item.class_code}
                  </Button>
                ))}
              </Space>
            </div>
          )}
        </div>
      </div>

      {/* 单本字典词条查看 / 本地维护弹窗 */}
      <Modal
        open={activeTermCategory !== null}
        onCancel={closeTermsModal}
        footer={null}
        width={940}
        destroyOnClose
        title={
          activeTermCategory ? (
            <Space size={8} wrap>
              <span>{activeTermLabel}</span>
              <span className={activeKindMeta.pill}>{activeKindMeta.label}</span>
              <span className="tpl-code" style={{ fontWeight: 400 }}>
                {activeTermCategory.display_table || activeTermCategory.dict_table || '本地权威词典'}
              </span>
            </Space>
          ) : ''
        }
      >
        {activeTermCategory && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, gap: 10, flexWrap: 'wrap' }}>
              <div className="tpl-meta-row" style={{ marginTop: 0 }}>
                <span>
                  共 <strong style={{ color: '#0f172a' }}>{activeTermCategory.terms.toLocaleString()}</strong> 条
                  {activeTermCategory.last_import ? ` · 导入于 ${formatTime(activeTermCategory.last_import)}` : ''}
                </span>
                {activeBoundRows.length > 0 && (
                  <span>挂载类：{activeBoundRows.map((r) => r.class_name || r.class_code).join('、')}</span>
                )}
              </div>
              <Space size={8}>
                {activeTermCategory.oracle_source_code && (
                  <Button
                    size="small"
                    type="primary"
                    icon={<CloudDownloadOutlined />}
                    loading={importingCode === activeTermCategory.oracle_source_code}
                    disabled={importingAll && importingCode !== activeTermCategory.oracle_source_code}
                    onClick={() => void importSource(activeTermCategory.oracle_source_code!, activeTermLabel)}
                  >
                    刷新镜像
                  </Button>
                )}
                {!activeTermCategory.editable && (
                  <Button size="small" icon={<SettingOutlined />} onClick={() => openEditCategory(activeTermCategory)}>
                    更换字典
                  </Button>
                )}
              </Space>
            </div>

            <CategoryTermSearch
              key={activeTermCategory.category}
              category={activeTermCategory.category}
              label={activeTermLabel}
              editable={Boolean(activeTermCategory.editable)}
              onMutated={() => void reload()}
            />
          </div>
        )}
      </Modal>

      {/* 新增 / 编辑类绑定弹窗 */}
      <Modal
        open={editingClass !== null}
        title={editingClass?.mode === 'create' ? '新增类字典绑定' : `编辑类绑定 · ${editingClass?.row?.class_name || editingClass?.row?.class_code || ''}`}
        onCancel={() => setEditingClass(null)}
        onOk={() => void submitClassBinding()}
        okText="保存"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        width={480}
      >
        <Form form={classForm} layout="vertical" initialValues={{ enabled: true }}>
          <Form.Item
            name="class_code"
            label="图谱类编码"
            rules={[{ required: true, message: '请输入类编码，如 TcmPrescription' }]}
            extra="对应图谱元模型中的 classCode"
          >
            <Input placeholder="如 TcmPrescription / Component" disabled={editingClass?.mode === 'edit'} />
          </Form.Item>

          <Form.Item
            name="category"
            label="归属字典"
            rules={[{ required: true, message: '请选择字典类别' }]}
            extra="自动继承该字典配置，不会影响同字典下的其他类"
          >
            <AutoComplete
              placeholder="选择字典，如 disease / tcm / drug"
              options={(payload?.options.categories ?? []).map((c) => ({
                value: c,
                label: `${dictDisplayName(c)}（${c}）`,
              }))}
              filterOption={(input, option) =>
                String(option?.value ?? '').toLowerCase().includes(input.toLowerCase()) ||
                String(option?.label ?? '').includes(input)
              }
            />
          </Form.Item>

          {previewCategoryInfo && (
            <div
              style={{
                marginBottom: 16,
                padding: '10px 12px',
                borderRadius: 8,
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                fontSize: 12.5,
                color: '#475569',
              }}
            >
              <div style={{ fontWeight: 500, color: '#0f172a', marginBottom: 2 }}>
                关联字典：{previewCategoryInfo.label}
              </div>
              <div className="tpl-code">
                {previewCategoryInfo.dict_code ? `${previewCategoryInfo.dict_code} · ` : ''}
                {previewCategoryInfo.table}
              </div>
            </div>
          )}

          <Form.Item name="enabled" label="启用挂码与业务库同步" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      {/* 更换整本字典身份弹窗 */}
      <Modal
        open={editingCategory !== null}
        title={editingCategory ? `更换字典源 · ${dictDisplayName(editingCategory.category)}` : ''}
        onCancel={() => setEditingCategory(null)}
        onOk={() => void submitCategoryIdentity()}
        okText="确认更换"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        width={520}
      >
        {editingCategory && (
          <Form form={categoryForm} layout="vertical">
            {affectedGraphClassesForEdit.length > 0 && (
              <div
                style={{
                  marginBottom: 16,
                  padding: '10px 12px',
                  borderRadius: 8,
                  background: '#fffbeb',
                  border: '1px solid #fde68a',
                  fontSize: 12.5,
                  color: '#92400e',
                }}
              >
                将同步更新挂载在此字典的 {affectedGraphClassesForEdit.length} 个图谱类：
                <strong>{affectedGraphClassesForEdit.join('、')}</strong>。清空字典编码会使这些类停止挂码与写 DICT_ID。
              </div>
            )}
            <Form.Item
              name="dict_code"
              label="业务字典身份"
              extra="留空表示暂不挂业务字典码"
            >
              <AutoComplete
                allowClear
                placeholder="选择或输入字典编码，如 ICD10_DICT / TCM_KNOWLEDGE"
                options={(payload?.options.identities ?? []).map((identity) => ({
                  value: identity.dict_code,
                  label: `${identity.dict_name}（${identity.dict_code} · ${identity.dict_table}${identity.type_filter ? ` TYPE=${identity.type_filter}` : ''}）`,
                }))}
                filterOption={(input, option) =>
                  String(option?.value ?? '').toLowerCase().includes(input.toLowerCase()) ||
                  String(option?.label ?? '').includes(input)
                }
              />
            </Form.Item>
          </Form>
        )}
      </Modal>
    </>
  );
}
