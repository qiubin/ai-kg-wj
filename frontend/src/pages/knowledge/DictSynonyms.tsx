import { QueryBar, useQueryDraft } from '../../components/QueryBar';
import {
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
} from '@ant-design/icons';
import {
  AutoComplete,
  Button,
  Checkbox,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Switch,
  Tooltip,
  Typography,
  message,
} from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DEFAULT_TABLE_PAGE_SIZE } from '../../utils/tablePagination';
import { SeqTable } from '../../components/SeqTable';
import { SEARCHABLE_SELECT } from '../../utils/selectSearch';
import {
  aiSuggestLocalSynonyms,
  batchCreateLocalSynonyms,
  createLocalSynonyms,
  deleteLocalSynonym,
  listLocalSynonyms,
  searchDictTermsForSynonym,
  updateLocalSynonym,
  type DictTermOption,
  type LocalSynonymAltCode,
  type LocalSynonymAiSuggestResult,
  type LocalSynonymAiSuggestion,
  type LocalSynonymItem,
  type LocalSynonymListPayload,
} from '../../api/dictSynonyms';

function formatTime(value?: string): string {
  if (!value) return '—';
  return value.replace('T', ' ').replace('Z', '').slice(0, 16);
}

function errDetail(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
  return detail || fallback;
}

function altCodeHint(altCodes: LocalSynonymAltCode[]): string {
  const codes = altCodes.map((alt) => `${alt.code}（${alt.term}）`).join('、');
  return `该标准词在字典里还有编码 ${codes}，同义词会分散到两套编码上，建议先统一编码`;
}

const DEFAULT_CATEGORY_LABELS: Record<string, string> = {
  lab_subitem: '检验项目指标',
  exam_basis: '检查所见（本地词典）',
  disease: 'ICD10 疾病',
  drug: '药品',
  symptom: '症状',
  lab: '检验项目',
  exam: '检查项目',
  treatment: '治疗',
  procedure: '手术/操作',
  tcm: '中医方剂/中成药',
};

/**
 * 同义词管理：独立管理 knowledge 本地同义词表（dict_synonyms），与字典镜像表完全解耦。
 * 抽取期由 DictMatcher 与 ExamBasisDict 自动叠加生效，新增/启停/删除即时刷新缓存。
 */
export function DictSynonyms() {
  const [payload, setPayload] = useState<LocalSynonymListPayload | null>(null);
  const [loading, setLoading] = useState(false);

  // 列表筛选与服务端分页
  const [category, setCategory] = useState<string | undefined>(undefined);
  const [source, setSource] = useState<string | undefined>(undefined);
  const [enabledFilter, setEnabledFilter] = useState<boolean | undefined>(undefined);
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_TABLE_PAGE_SIZE);

  // 新增弹窗
  const [addOpen, setAddOpen] = useState(false);
  const [addSaving, setAddSaving] = useState(false);
  const [addForm] = Form.useForm();
  const addCategory = Form.useWatch('category', addForm) as string | undefined;
  const [termOptions, setTermOptions] = useState<DictTermOption[]>([]);
  const [termSearching, setTermSearching] = useState(false);
  const searchTimerRef = useRef<number | null>(null);

  // 编辑弹窗
  const [editingItem, setEditingItem] = useState<LocalSynonymItem | null>(null);
  const [editSaving, setEditSaving] = useState(false);
  const [editForm] = Form.useForm();

  // AI 生成同义词建议弹窗
  const [aiOpen, setAiOpen] = useState(false);
  const [aiMode, setAiMode] = useState<'disease' | 'pending'>('disease');
  const [aiDisease, setAiDisease] = useState('');
  const [aiIncludeLab, setAiIncludeLab] = useState(true);
  const [aiIncludeExam, setAiIncludeExam] = useState(true);
  const [aiPendingCategory, setAiPendingCategory] = useState<string | undefined>(undefined);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiSaving, setAiSaving] = useState(false);
  const [aiResult, setAiResult] = useState<LocalSynonymAiSuggestResult | null>(null);
  const [aiSuggestions, setAiSuggestions] = useState<(LocalSynonymAiSuggestion & { key: string })[]>([]);
  const [aiSelectedKeys, setAiSelectedKeys] = useState<React.Key[]>([]);

  const latestRequest = useRef(0);
  const reload = useCallback(
    async (targetPage = page, targetSize = pageSize) => {
      const request = ++latestRequest.current;
      setLoading(true);
      try {
        const res = await listLocalSynonyms({
          category,
          source,
          enabled: enabledFilter,
          q: keyword.trim() || undefined,
          limit: targetSize,
          offset: (targetPage - 1) * targetSize,
        });
        if (request === latestRequest.current) setPayload(res);
      } catch {
        if (request === latestRequest.current) message.error('同义词列表加载失败');
      } finally {
        if (request === latestRequest.current) setLoading(false);
      }
    },
    [category, source, enabledFilter, keyword, page, pageSize],
  );

  useEffect(() => {
    void reload(page, pageSize);
  }, [reload, page, pageSize]);

  const categoryLabels = useMemo(
    () => ({ ...DEFAULT_CATEGORY_LABELS, ...(payload?.category_labels ?? {}) }),
    [payload?.category_labels],
  );

  const categoryOptions = useMemo(
    () =>
      Object.entries(categoryLabels).map(([value, label]) => ({
        value,
        label,
      })),
    [categoryLabels],
  );

  // 新增弹窗：按所选字典远程检索标准词
  const fetchTermOptions = useCallback(async (cat?: string, q?: string) => {
    if (!cat) {
      setTermOptions([]);
      return;
    }
    setTermSearching(true);
    try {
      setTermOptions(await searchDictTermsForSynonym(cat, q, 30));
    } catch {
      setTermOptions([]);
    } finally {
      setTermSearching(false);
    }
  }, []);

  useEffect(() => {
    if (!addOpen) return;
    addForm.setFieldValue('target', undefined);
    void fetchTermOptions(addCategory, '');
  }, [addOpen, addCategory, addForm, fetchTermOptions]);

  const handleTermSearch = (val: string) => {
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    searchTimerRef.current = window.setTimeout(() => {
      void fetchTermOptions(addCategory, val);
    }, 220);
  };

  const openAddModal = () => {
    addForm.resetFields();
    addForm.setFieldsValue({
      category: category || 'lab_subitem',
      target: undefined,
      synonyms: '',
      enabled: true,
    });
    setAddOpen(true);
  };

  const submitAdd = async () => {
    try {
      const values = await addForm.validateFields();
      const targetVal = values.target as { value: string; label: string } | undefined;
      const picked = termOptions.find((t) => `${t.code}::${t.term}` === targetVal?.value);
      const [fallbackCode, ...restTerm] = String(targetVal?.value || '').split('::');
      const targetCode = picked?.code || fallbackCode;
      const targetTerm = picked?.term || restTerm.join('::');
      if (!targetCode || !targetTerm) {
        message.warning('请选择目标标准词');
        return;
      }
      setAddSaving(true);
      const res = await createLocalSynonyms({
        category: values.category,
        target_code: targetCode,
        target_term: targetTerm,
        synonyms: values.synonyms,
        source: 'manual',
        enabled: values.enabled !== false,
      });
      if (res.conflicts.length > 0) {
        const desc = res.conflicts
          .slice(0, 3)
          .map((c) => `「${c.synonym}」已指向 ${c.existing_term}(${c.existing_code})`)
          .join('；');
        message.warning(`新增 ${res.added} 条；${res.conflicts.length} 条冲突已跳过：${desc}`);
      } else if (res.added > 0) {
        message.success(
          `已新增 ${res.added} 条同义词${res.skipped.length ? `（跳过 ${res.skipped.length} 条重复项）` : ''}`,
        );
      } else {
        message.info('没有新增条目（均已存在或与标准词相同）');
      }
      if (res.alt_codes?.length) {
        message.warning(altCodeHint(res.alt_codes), 8);
      }
      setAddOpen(false);
      setPage(1);
      await reload(1, pageSize);
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(errDetail(err, '新增失败'));
    } finally {
      setAddSaving(false);
    }
  };

  const openEditModal = (row: LocalSynonymItem) => {
    setEditingItem(row);
    editForm.setFieldsValue({ synonym: row.synonym, enabled: row.enabled });
  };

  const submitEdit = async () => {
    if (!editingItem) return;
    try {
      const values = await editForm.validateFields();
      setEditSaving(true);
      await updateLocalSynonym(editingItem.id, {
        synonym: String(values.synonym || '').trim(),
        enabled: values.enabled,
      });
      message.success('同义词已更新');
      setEditingItem(null);
      await reload();
    } catch (err: unknown) {
      if (err && typeof err === 'object' && 'errorFields' in err) return;
      message.error(errDetail(err, '更新失败'));
    } finally {
      setEditSaving(false);
    }
  };

  const toggleEnabled = async (row: LocalSynonymItem, enabled: boolean) => {
    try {
      await updateLocalSynonym(row.id, { enabled });
      await reload();
    } catch (err) {
      message.error(errDetail(err, '状态更新失败'));
    }
  };

  const handleDelete = async (row: LocalSynonymItem) => {
    try {
      await deleteLocalSynonym(row.id);
      message.success(`已删除同义词「${row.synonym}」`);
      await reload();
    } catch (err) {
      message.error(errDetail(err, '删除失败'));
    }
  };

  const diseaseAutoOptions = useMemo(
    () => (payload?.disease_options ?? []).map((name) => ({ value: name, label: name })),
    [payload?.disease_options],
  );

  // ── AI 生成同义词建议 ───────────────────────────────────────────────────

  const openAiModal = () => {
    setAiMode('disease');
    setAiDisease((prev) => prev || payload?.disease_options?.[0] || '');
    setAiIncludeLab(true);
    setAiIncludeExam(true);
    setAiPendingCategory(category);
    setAiResult(null);
    setAiSuggestions([]);
    setAiSelectedKeys([]);
    setAiOpen(true);
  };

  const runAiSuggest = async () => {
    if (aiMode === 'disease') {
      if (!aiDisease.trim()) {
        message.warning('请输入或选择一个病种名称');
        return;
      }
      if (!aiIncludeLab && !aiIncludeExam) {
        message.warning('请至少勾选检验依据或检查依据之一');
        return;
      }
    }
    setAiLoading(true);
    try {
      const res =
        aiMode === 'disease'
          ? await aiSuggestLocalSynonyms({
              mode: 'disease',
              disease_name: aiDisease.trim(),
              include_lab: aiIncludeLab,
              include_exam: aiIncludeExam,
            })
          : await aiSuggestLocalSynonyms({
              mode: 'pending',
              category: aiPendingCategory,
              limit: 30,
            });
      setAiResult(res);
      const list = (res.suggestions || []).map((item, idx) => ({
        ...item,
        key: `${item.category}::${item.target_code}::${item.synonym}::${idx}`,
      }));
      setAiSuggestions(list);
      setAiSelectedKeys(list.map((i) => i.key));
      if (list.length === 0) {
        message.info(
          aiMode === 'disease'
            ? `围绕「${aiDisease.trim()}」暂无可新增的同义词建议（或均已录入）`
            : `扫描了 ${res.scanned_terms} 个缺码节点，暂无可自动对齐的同义词建议`,
        );
      }
    } catch (err) {
      message.error(errDetail(err, 'AI 生成失败'));
    } finally {
      setAiLoading(false);
    }
  };

  const commitAiSuggestions = async () => {
    const picked = aiSuggestions.filter((item) => aiSelectedKeys.includes(item.key));
    if (!picked.length) {
      message.warning('请先勾选要写入的条目');
      return;
    }
    setAiSaving(true);
    try {
      const res = await batchCreateLocalSynonyms(
        picked.map((p) => ({
          category: p.category,
          target_code: p.target_code,
          target_term: p.target_term,
          synonym: p.synonym,
          source: 'ai',
          is_new_term: p.is_new_term,
        })),
      );
      const parts: string[] = [];
      if (res.added > 0) parts.push(`写入 ${res.added} 条同义词`);
      const deferred = res.deferred_synonyms ?? [];
      if (parts.length > 0) {
        message.success(
          `已${parts.join('，')}${res.conflicts.length ? `（跳过 ${res.conflicts.length} 条冲突）` : ''}`,
        );
      } else if (deferred.length === 0) {
        message.info('没有新增条目（均已存在）');
      }
      if (deferred.length > 0) {
        message.warning(
          `新词已转为字典补充审核的候选，发布后再补同义词：${deferred.map((d) => d.term).join('、')}`,
          8,
        );
      }
      if (res.errors?.length) {
        message.error(
          `${res.errors.length} 条未写入：${res.errors.map((e) => `「${e.synonym}」${e.reason}`).join('；')}`,
          8,
        );
      }
      setAiOpen(false);
      setPage(1);
      await reload(1, pageSize);
    } catch (err) {
      message.error(errDetail(err, '写入失败'));
    } finally {
      setAiSaving(false);
    }
  };

  const search = useQueryDraft(
    { category, source, enabledFilter, keyword },
    { category: undefined, source: undefined, enabledFilter: undefined, keyword: '' },
    next => {
      setCategory(next.category);
      setSource(next.source);
      setEnabledFilter(next.enabledFilter);
      setKeyword(next.keyword);
      setPage(1);
    },
  );
  const stats = payload?.stats;

  const columns = [
    {
      title: '同义词 / 缩写',
      dataIndex: 'synonym',
      render: (v: string) => <span style={{ fontWeight: 500, color: '#0f172a' }}>{v}</span>,
    },
    {
      title: '映射标准词',
      width: 280,
      render: (_: unknown, row: LocalSynonymItem) => (
        <div>
          <Space size={6} wrap>
            <span style={{ color: '#0f172a', fontSize: 13.5 }}>{row.target_term}</span>
            {row.alt_codes?.length > 0 && (
              <Tooltip
                title={
                  <div>
                    <div>该标准词在字典里还挂着别的编码，同义词会分散到多套编码上：</div>
                    {row.alt_codes.map((alt) => (
                      <div key={alt.code}>{alt.code}（{alt.term}）</div>
                    ))}
                  </div>
                }
              >
                <span
                  className="tpl-pill"
                  style={{ background: '#fffbeb', color: '#b45309', borderColor: '#fde68a', cursor: 'help' }}
                >
                  同概念另有编码
                </span>
              </Tooltip>
            )}
          </Space>
          <div className="tpl-code" style={{ marginTop: 2 }}>{row.target_code}</div>
        </div>
      ),
    },
    {
      title: '所属字典',
      dataIndex: 'category',
      width: 170,
      render: (cat: string, row: LocalSynonymItem) => (
        <span className="tpl-pill">{row.category_label || categoryLabels[cat] || cat}</span>
      ),
    },
    {
      title: '来源',
      dataIndex: 'source',
      width: 100,
      render: (s: string) => (
        <span className="tpl-meta-item" style={{ fontSize: 13, color: '#475569' }}>
          <span className={`tpl-dot ${s === 'ai' ? 'tpl-dot-info' : 'tpl-dot-ok'}`} />
          <span>{s === 'ai' ? 'AI 生成' : '人工'}</span>
        </span>
      ),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      width: 150,
      render: (v: string) => <span style={{ color: '#64748b', fontSize: 12.5 }}>{formatTime(v)}</span>,
    },
    {
      title: '启用',
      width: 76,
      align: 'center' as const,
      render: (_: unknown, row: LocalSynonymItem) => (
        <Switch size="small" checked={row.enabled} onChange={(checked) => void toggleEnabled(row, checked)} />
      ),
    },
    {
      title: '操作',
      width: 120,
      align: 'right' as const,
      render: (_: unknown, row: LocalSynonymItem) => (
        <Space size={2}>
          <Button type="link" size="small" onClick={() => openEditModal(row)}>编辑</Button>
          <Popconfirm
            title={`删除同义词「${row.synonym}」？`}
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={() => void handleDelete(row)}
          >
            <Button type="link" size="small" danger>删除</Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <>
      <div className="tpl-main">
        <div className="tpl-main-header">
          <div>
            <h2 className="tpl-main-title">同义词管理</h2>
            <div className="tpl-meta-row">
              <span>独立维护本地同义词与临床缩写（不改动字典源镜像，抽取匹配时自动叠加生效）</span>
              {stats && (
                <span>
                  共 {stats.total} 条 · 已启用 {stats.enabled} · 人工 {stats.manual} · AI {stats.ai}
                </span>
              )}
            </div>
          </div>

          <Space size={8} wrap>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void reload()}>
              刷新
            </Button>
            <Button icon={<RobotOutlined />} onClick={openAiModal}>
              AI 生成同义词
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openAddModal}>
              新增同义词
            </Button>
          </Space>
        </div>

        <div className="tpl-toolbar">
          <QueryBar {...search.bar} loading={loading}>
            <Select
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="全部字典"
              style={{ width: 185 }}
              value={search.draft.category}
              onChange={val => search.update({ category: val })}
              options={categoryOptions}
            />
            <Select
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="全部来源"
              style={{ width: 125 }}
              value={search.draft.source}
              onChange={val => search.update({ source: val })}
              options={[
                { value: 'manual', label: '人工维护' },
                { value: 'ai', label: 'AI 生成' },
              ]}
            />
            <Select
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="全部状态"
              style={{ width: 120 }}
              value={search.draft.enabledFilter === undefined ? undefined : search.draft.enabledFilter ? '1' : '0'}
              onChange={val => search.update({ enabledFilter: val === undefined ? undefined : val === '1' })}
              options={[
                { value: '1', label: '已启用' },
                { value: '0', label: '已停用' },
              ]}
            />
            <Input
              allowClear
              placeholder="搜索同义词、标准词或编码"
              style={{ width: 230 }}
              value={search.draft.keyword}
              onChange={e => search.update({ keyword: e.target.value })}
            />
          </QueryBar>

          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            共 {payload?.total ?? 0} 条
          </Typography.Text>
        </div>

        <div className="tpl-table-wrap">
          <SeqTable<LocalSynonymItem>
            className="borderless-table"
            size="middle"
            rowKey="id"
            loading={loading}
            columns={columns}
            dataSource={payload?.items ?? []}
            pagination={{
              current: page,
              pageSize,
              total: payload?.total ?? 0,
              showSizeChanger: true,
              pageSizeOptions: [DEFAULT_TABLE_PAGE_SIZE, 20, 50, 100],
              showTotal: (t) => `共 ${t} 条`,
              onChange: (nextPage, nextSize) => {
                const sizeChanged = nextSize !== pageSize;
                setPageSize(nextSize);
                setPage(sizeChanged ? 1 : nextPage);
              },
            }}
            locale={{
              emptyText: (
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description="暂无本地同义词，可点击右上角「AI 生成同义词」按病种或缺码节点批量生成"
                />
              ),
            }}
          />
        </div>
      </div>

      {/* 新增同义词弹窗 */}
      <Modal
        title="新增同义词"
        open={addOpen}
        onCancel={() => setAddOpen(false)}
        onOk={() => void submitAdd()}
        okText="保存"
        cancelText="取消"
        confirmLoading={addSaving}
        destroyOnClose
        width={520}
      >
        <Form form={addForm} layout="vertical" initialValues={{ enabled: true }}>
          <Form.Item
            name="category"
            label="所属字典"
            rules={[{ required: true, message: '请选择所属字典' }]}
          >
            <Select options={categoryOptions} placeholder="选择字典类别" />
          </Form.Item>

          <Form.Item
            name="target"
            label="目标标准词"
            rules={[{ required: true, message: '请搜索并选择目标标准词' }]}
            extra="从对应字典的标准词条中检索选择"
          >
            <Select
              labelInValue
              showSearch
              filterOption={false}
              loading={termSearching}
              onSearch={handleTermSearch}
              placeholder="输入标准词名称或编码检索，如：肌钙蛋白"
              notFoundContent={termSearching ? '检索中…' : '暂无匹配词条'}
              options={termOptions.map((t) => ({
                value: `${t.code}::${t.term}`,
                label: `${t.term}（${t.code}）`,
              }))}
            />
          </Form.Item>

          <Form.Item
            name="synonyms"
            label="同义词 / 简称 / 缩写"
            rules={[{ required: true, whitespace: true, message: '请输入至少一个同义词' }]}
            extra="支持一次录入多个，用逗号、分号或换行分隔（如：cTnI, 心脏肌钙蛋白I）"
          >
            <Input.TextArea rows={3} placeholder="例如：cTnI, 心肌肌钙蛋白I" />
          </Form.Item>

          <Form.Item name="enabled" label="立即启用" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      {/* 编辑同义词弹窗 */}
      <Modal
        title={editingItem ? `编辑同义词 · ${editingItem.target_term}` : '编辑同义词'}
        open={editingItem !== null}
        onCancel={() => setEditingItem(null)}
        onOk={() => void submitEdit()}
        okText="保存"
        cancelText="取消"
        confirmLoading={editSaving}
        destroyOnClose
        width={460}
      >
        {editingItem && (
          <Form form={editForm} layout="vertical">
            <div
              style={{
                marginBottom: 14,
                padding: '8px 12px',
                borderRadius: 8,
                background: '#f8fafc',
                border: '1px solid #e2e8f0',
                fontSize: 12.5,
                color: '#475569',
              }}
            >
              映射目标：<strong style={{ color: '#0f172a' }}>{editingItem.target_term}</strong>
              {' · '}
              <span className="tpl-code">{editingItem.target_code}</span>
            </div>
            <Form.Item
              name="synonym"
              label="同义词 / 缩写"
              rules={[{ required: true, whitespace: true, message: '请输入同义词' }]}
            >
              <Input />
            </Form.Item>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Form>
        )}
      </Modal>

      {/* AI 生成同义词建议弹窗 */}
      <Modal
        title="AI 生成同义词建议"
        open={aiOpen}
        onCancel={() => setAiOpen(false)}
        width={880}
        destroyOnClose
        footer={[
          <Button key="cancel" onClick={() => setAiOpen(false)}>取消</Button>,
          <Button
            key="commit"
            type="primary"
            disabled={aiSelectedKeys.length === 0}
            loading={aiSaving}
            onClick={() => void commitAiSuggestions()}
          >
            写入已选（{aiSelectedKeys.length} 条）
          </Button>,
        ]}
      >
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            marginBottom: 14,
          }}
        >
          <Segmented
            value={aiMode}
            onChange={(val) => {
              setAiMode(val as 'disease' | 'pending');
              setAiResult(null);
              setAiSuggestions([]);
              setAiSelectedKeys([]);
            }}
            options={[
              { value: 'disease', label: '按病种生成' },
              { value: 'pending', label: '扫描当前缺码节点' },
            ]}
          />
          <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
            {aiMode === 'disease'
              ? '输入病种，自动召回核心检验指标与检查所见的临床同义词，并锚定到本地真实标准码'
              : '免输入：直接扫描图谱中当前缺码节点，用 AI 对齐标准字典码'}
          </Typography.Text>
        </div>

        {aiMode === 'disease' ? (
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 12,
              marginBottom: 14,
            }}
          >
            <AutoComplete
              style={{ width: 300 }}
              value={aiDisease}
              onChange={setAiDisease}
              options={diseaseAutoOptions}
              filterOption={(input, option) =>
                String(option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase())
              }
            >
              <Input
                allowClear
                placeholder="输入或选择病种，如：急性心肌梗死、心力衰竭"
                onPressEnter={() => void runAiSuggest()}
              />
            </AutoComplete>
            <Checkbox checked={aiIncludeLab} onChange={(e) => setAiIncludeLab(e.target.checked)}>
              检验依据（检验项目指标）
            </Checkbox>
            <Checkbox checked={aiIncludeExam} onChange={(e) => setAiIncludeExam(e.target.checked)}>
              检查依据（检查所见）
            </Checkbox>
            <Button type="primary" icon={<RobotOutlined />} loading={aiLoading} onClick={() => void runAiSuggest()}>
              AI 生成建议
            </Button>
          </div>
        ) : (
          <Space size={10} wrap style={{ marginBottom: 14 }}>
            <Select
              allowClear
              showSearch={SEARCHABLE_SELECT}
              placeholder="全部字典"
              style={{ width: 200 }}
              value={aiPendingCategory}
              onChange={setAiPendingCategory}
              options={categoryOptions}
            />
            <Button type="primary" icon={<RobotOutlined />} loading={aiLoading} onClick={() => void runAiSuggest()}>
              扫描缺码节点
            </Button>
          </Space>
        )}

        {aiResult && (
          <div style={{ marginBottom: 10, fontSize: 12.5, color: '#64748b' }}>
            {aiResult.mode === 'disease' ? (
              <>
                围绕「<strong style={{ color: '#0f172a' }}>{aiResult.disease_name}</strong>」匹配到{' '}
                {aiResult.lab_matched_terms ?? 0} 项检验指标、{aiResult.exam_matched_terms ?? 0} 项已有检查所见
                {(aiResult.new_exam_terms ?? 0) > 0 ? `、${aiResult.new_exam_terms} 项新检查所见（采纳后转为审核候选）` : ''}，共生成{' '}
                <strong style={{ color: '#0f172a' }}>{aiSuggestions.length}</strong> 条去重无冲突建议
                {aiResult.unmatched_lab && aiResult.unmatched_lab.length > 0 && (
                  <Tooltip title={`未在本地检验项目指标字典中命中：${aiResult.unmatched_lab.join('、')}`}>
                    <span style={{ marginLeft: 8, color: '#94a3b8', cursor: 'help', textDecoration: 'underline dotted' }}>
                      另有 {aiResult.unmatched_lab.length} 项检验指标未命中字典
                    </span>
                  </Tooltip>
                )}
              </>
            ) : (
              <>
                本次扫描 {aiResult.scanned_terms} 个缺码节点，对齐到{' '}
                <strong style={{ color: '#0f172a' }}>{aiSuggestions.length}</strong> 条无冲突同义词建议
              </>
            )}
          </div>
        )}

        <SeqTable<LocalSynonymAiSuggestion & { key: string }>
          className="borderless-table"
          size="small"
          rowKey="key"
          loading={aiLoading}
          dataSource={aiSuggestions}
          pagination={{ pageSize: DEFAULT_TABLE_PAGE_SIZE, showSizeChanger: false, hideOnSinglePage: true }}
          rowSelection={{
            selectedRowKeys: aiSelectedKeys,
            onChange: (keys) => setAiSelectedKeys(keys),
          }}
          columns={[
            {
              title: '所属字典',
              dataIndex: 'category',
              width: 155,
              render: (cat: string, row) => (
                <span className="tpl-pill">{row.category_label || categoryLabels[cat] || cat}</span>
              ),
            },
            {
              title: '候选同义词 / 缩写',
              dataIndex: 'synonym',
              render: (v: string, row) => (
                <Space size={6}>
                  <span style={{ fontWeight: 500, color: '#0f172a' }}>{v}</span>
                  {row.is_new_term && v === row.target_term && (
                    <span style={{ fontSize: 11.5, color: '#0f766e' }}>（新词，采纳后转为审核候选）</span>
                  )}
                </Space>
              ),
            },
            {
              title: '映射标准词',
              dataIndex: 'target_term',
              render: (v: string, row) => (
                <Space size={6} wrap>
                  <span>{v}</span>
                  {row.is_new_term && (
                    <span
                      className="tpl-pill"
                      style={{ background: '#ecfdf5', color: '#047857', borderColor: '#a7f3d0' }}
                    >
                      新词 · 转审核候选
                    </span>
                  )}
                </Space>
              ),
            },
            {
              title: '标准编码',
              dataIndex: 'target_code',
              width: 155,
              render: (v: string) => <span className="tpl-code">{v}</span>,
            },
          ]}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={
                  aiMode === 'disease'
                    ? '输入病种（如：急性心肌梗死）并点击「AI 生成建议」，自动补充检验与检查依据同义词'
                    : '点击「扫描缺码节点」，自动从当前图谱缺码项中对齐标准码并生成同义词'
                }
              />
            ),
          }}
        />
      </Modal>
    </>
  );
}
