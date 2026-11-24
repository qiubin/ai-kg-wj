import { FileTextOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tooltip, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { DocumentItem } from '../../../types';
import {
  DEFAULT_LABEL_MAP,
  GRAPH_QUALITY_FLAG_LABELS,
  scoreDetail,
  storedScore,
  type MergeNodeRow,
} from './constants';

export interface SourceViewArgs {
  docId: string;
  chunkIndex: number | undefined;
  quote: string;
  page?: number;
  section?: string;
}

export type NodeTableRow = MergeNodeRow & {
  is_synced?: boolean;
  evidence_json?: string;
  properties?: Record<string, unknown>;
  quality_flags?: string[] | string;
  ai_verdict?: string | null;
  ai_reason?: string | null;
  ai_confidence?: number | null;
  created_at?: string;
};

function parseFlags(raw?: string[] | string): string[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.map(String);
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.map(String) : [];
  } catch {
    return [];
  }
}

const AI_VERDICT_LABEL: Record<string, string> = {
  approve: 'AI 建议通过',
  reject: 'AI 建议拒绝',
  uncertain: 'AI 存疑',
};

export function buildNodeTableColumns({
  labelToNameMap,
  docMap,
  relationsByNodeId,
  openSourceView,
  openNodeDrawer,
  openResolveExamBasis,
  approveNode,
  executeSync,
  handleDeleteNode,
}: {
  labelToNameMap: Record<string, string>;
  docMap: Record<string, DocumentItem>;
  relationsByNodeId: Record<string, { id: string }[]>;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  openNodeDrawer: (row: NodeTableRow) => void;
  openResolveExamBasis: (row: NodeTableRow) => void;
  approveNode: (row: NodeTableRow) => void;
  executeSync: (nodeIds?: string[]) => void;
  handleDeleteNode: (node: NodeTableRow) => void;
}): ColumnsType<NodeTableRow> {
  return [
    {
      title: '状态',
      width: 98,
      render: (_, r) => {
        if (r.status === 'pending') {
          const flags = parseFlags(r.quality_flags);
          const reasons = flags.map((f) => GRAPH_QUALITY_FLAG_LABELS[f] || f);
          const aiNote = r.ai_verdict
            ? `${AI_VERDICT_LABEL[r.ai_verdict] || r.ai_verdict}${r.ai_reason ? `：${r.ai_reason}` : ''}`
            : '';
          return (
            <Tooltip
              title={
                <div style={{ fontSize: 12, lineHeight: 1.6 }}>
                  <div style={{ fontWeight: 600 }}>待处理（暂不参与同步）</div>
                  {reasons.length > 0 && <div>拦截原因：{reasons.join('；')}</div>}
                  {aiNote && <div style={{ marginTop: 4 }}>{aiNote}</div>}
                </div>
              }
            >
              <span className="tpl-meta-item" style={{ color: '#b45309', fontSize: 13 }}>
                <span className="tpl-dot tpl-dot-warn" />
                <span>待处理</span>
              </span>
            </Tooltip>
          );
        }
        if (r.is_synced) {
          return (
            <span className="tpl-meta-item" style={{ color: '#0e7490', fontSize: 13 }}>
              <span className="tpl-dot tpl-dot-ok" />
              <span>已同步</span>
            </span>
          );
        }
        return (
          <span className="tpl-meta-item" style={{ color: '#64748b', fontSize: 13 }}>
            <span className="tpl-dot tpl-dot-muted" />
            <span>未同步</span>
          </span>
        );
      },
    },
    {
      title: '实体名称',
      dataIndex: 'name',
      ellipsis: true,
      render: (v: string, r) => {
        const conflictCount = Object.keys(r.conflicts || {}).length;
        const flags = parseFlags(r.quality_flags);
        const noBasisCode = r.status === 'pending' && flags.includes('basis_no_dict_code');
        return (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
            <Typography.Text strong style={{ fontSize: 13.5, color: '#0f172a' }} ellipsis={{ tooltip: v }}>
              {v}
            </Typography.Text>
            {noBasisCode && <span className="tpl-pill tpl-pill-warn">缺字典码</span>}
            {conflictCount > 0 && (
              <Tooltip title={`多篇文档存在 ${conflictCount} 项属性差异，点「详情」可对比选用`}>
                <span className="tpl-pill tpl-pill-gold">差异 {conflictCount}</span>
              </Tooltip>
            )}
          </div>
        );
      },
    },
    {
      title: '类别',
      dataIndex: 'label',
      width: 118,
      render: (v: string) => (
        <span className="tpl-pill">{labelToNameMap[v] || DEFAULT_LABEL_MAP[v] || v || '—'}</span>
      ),
    },
    {
      title: '标准编码',
      width: 136,
      ellipsis: true,
      render: (_: unknown, r) => {
        const propStr = (key: string): string => {
          const val = r.properties?.[key];
          return typeof val === 'string' ? val.trim() : '';
        };
        const dictCode = typeof r.dict_term_code === 'string' ? r.dict_term_code.trim() : '';
        const code = dictCode || propStr('code') || propStr('icd10');
        if (!code) {
          return <span style={{ color: '#94a3b8', fontSize: 12 }}>—</span>;
        }
        const fromDict = Boolean(dictCode);
        return (
          <Tooltip
            title={
              fromDict
                ? `字典标准编码（${r.dict_name || r.dict_code || '标准字典'}）`
                : '模板属性编码（未经字典校验）'
            }
          >
            <span
              className="tpl-code"
              style={{ color: fromDict ? '#0e7490' : '#64748b' }}
            >
              {code}
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: '可信度 / 原文',
      width: 128,
      sorter: (a, b) => storedScore(a) - storedScore(b),
      render: (_, r) => {
        const score = storedScore(r);
        const detail = scoreDetail(r);
        const flags = parseFlags(r.quality_flags);
        const flagText = flags.map((f) => GRAPH_QUALITY_FLAG_LABELS[f] || f).join('；');
        const dotClass = score >= 60 ? 'tpl-dot-ok' : score >= 30 ? 'tpl-dot-warn' : 'tpl-dot-err';

        let evDoc: {
          mention?: { doc_id?: string; quote?: string; page_no?: number; section?: string; chunk_index?: number };
          properties?: Record<string, unknown>;
        } = {};
        try {
          const parsed: unknown = JSON.parse(r.evidence_json || '');
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            evDoc = parsed as typeof evDoc;
          }
        } catch {
          evDoc = {};
        }
        const filled = Object.values(r.properties || {}).filter((val) => String(val ?? '').trim()).length;
        const grounded = evDoc.properties ? Object.keys(evDoc.properties).length : 0;
        const mention = evDoc.mention;
        const mentionDocId = typeof mention?.doc_id === 'string' && mention.doc_id ? mention.doc_id : (r.doc_id ?? '');
        const mentionQuote = typeof mention?.quote === 'string' ? mention.quote : '';
        const hasMention = mentionQuote.trim().length > 0;

        return (
          <Space size={8}>
            <Tooltip
              title={
                <div style={{ fontSize: 12, lineHeight: 1.6 }}>
                  <div style={{ fontWeight: 600, marginBottom: 4 }}>抽取可信度：{score}%</div>
                  {detail && (
                    <>
                      <div>• 身份 {Math.round((detail.identity ?? 0) * 100)}/100</div>
                      <div>
                        • 内容 {detail.content === null || detail.content === undefined
                          ? '不适用'
                          : `${detail.content_filled ?? 0}/${detail.content_expected ?? 0} 项必填属性`}
                      </div>
                      <div>• 证据 {Math.round((detail.evidence ?? 0) * 100)}/100</div>
                    </>
                  )}
                  {filled > 0 && <div>• 属性溯源：证据 {grounded}/{filled}</div>}
                  {flagText && <div style={{ color: '#fcd34d', marginTop: 4 }}>{flagText}</div>}
                </div>
              }
            >
              <span className="tpl-meta-item" style={{ fontVariantNumeric: 'tabular-nums', fontSize: 13, color: '#334155' }}>
                <span className={`tpl-dot ${dotClass}`} />
                <span>{score}%</span>
              </span>
            </Tooltip>
            {hasMention && (
              <Tooltip title={`点击定位原文：${mentionQuote.slice(0, 60)}${mentionQuote.length > 60 ? '…' : ''}`}>
                <Button
                  type="text"
                  size="small"
                  icon={<FileTextOutlined style={{ color: '#0e7490', fontSize: 13 }} />}
                  style={{ padding: '0 4px', height: 22 }}
                  onClick={(e) => {
                    e.stopPropagation();
                    openSourceView(
                      mentionDocId,
                      typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                      mentionQuote,
                      typeof mention?.page_no === 'number' ? mention.page_no : undefined,
                      typeof mention?.section === 'string' ? mention.section : undefined,
                    );
                  }}
                />
              </Tooltip>
            )}
          </Space>
        );
      },
    },
    {
      title: '关系',
      width: 66,
      align: 'right' as const,
      render: (_, row) => {
        const count = new Set((relationsByNodeId[row.id] ?? []).map((rel) => rel.id)).size;
        return (
          <span style={{ fontVariantNumeric: 'tabular-nums', color: count > 0 ? '#334155' : '#94a3b8', fontSize: 13 }}>
            {count}
          </span>
        );
      },
    },
    {
      title: '来源文档',
      dataIndex: 'doc_id',
      ellipsis: true,
      width: 195,
      render: (docId: string, row) => {
        const srcIds: string[] = Array.isArray(row.source_doc_ids) && row.source_doc_ids.length > 0
          ? row.source_doc_ids
          : (docId ? [docId] : []);
        const names = srcIds.map((id) => docMap[id]?.filename || docMap[id]?.title || id);
        if (srcIds.length > 1) {
          return (
            <Tooltip
              title={
                <div style={{ fontSize: 12, lineHeight: 1.7 }}>
                  <div style={{ fontWeight: 600, marginBottom: 2 }}>融合 {srcIds.length} 篇来源文档：</div>
                  {names.map((nm, idx) => <div key={srcIds[idx]}>• {nm}</div>)}
                </div>
              }
            >
              <Space size={6} style={{ maxWidth: '100%' }}>
                <Typography.Text style={{ fontSize: 13, color: '#475569', maxWidth: 125 }} ellipsis>
                  {names[0]}
                </Typography.Text>
                <span className="tpl-pill tpl-pill-teal">+{srcIds.length - 1}</span>
              </Space>
            </Tooltip>
          );
        }
        const docName = names[0];
        return docName ? (
          <Typography.Text style={{ fontSize: 13, color: '#475569' }} ellipsis={{ tooltip: docName }}>
            {docName}
          </Typography.Text>
        ) : (
          <span style={{ color: '#94a3b8', fontSize: 12 }}>—</span>
        );
      },
    },
    {
      title: '操作',
      width: 205,
      align: 'right' as const,
      render: (_, row) => {
        const isPending = row.status === 'pending';
        const canResolveBasis = isPending && row.label === 'ExamBasis' && !row.dict_term_code;
        return (
          <Space size={2}>
            <Button type="link" size="small" onClick={() => openNodeDrawer(row)}>
              详情
            </Button>
            {canResolveBasis && (
              <Button type="link" size="small" onClick={() => openResolveExamBasis(row)}>
                补字典
              </Button>
            )}
            {isPending ? (
              <Popconfirm
                title={`放行节点「${row.name}」？`}
                description="放行后状态变为可同步；如属检验依据请确认已补充标准编码"
                okText="放行"
                cancelText="取消"
                onConfirm={() => approveNode(row)}
              >
                <Button type="link" size="small">放行</Button>
              </Popconfirm>
            ) : (
              <Popconfirm
                title={`同步节点「${row.name}」到 CDSS？`}
                description="将同步该节点及其关联关系写入业务库（zycdss.neo4j_node / neo4j_relationship）"
                okText="同步"
                cancelText="取消"
                onConfirm={() => executeSync([row.id])}
              >
                <Button type="link" size="small">同步</Button>
              </Popconfirm>
            )}
            <Popconfirm
              title={`删除节点「${row.name}」？`}
              description="将同时清理关联关系与向量索引"
              okText="删除"
              okType="danger"
              cancelText="取消"
              onConfirm={() => handleDeleteNode(row)}
            >
              <Button danger type="link" size="small">删除</Button>
            </Popconfirm>
          </Space>
        );
      },
    },
  ];
}
