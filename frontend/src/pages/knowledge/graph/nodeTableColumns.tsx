import { DeploymentUnitOutlined, FileTextOutlined } from '@ant-design/icons';
import { Button, Popconfirm, Space, Tooltip, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { DiseaseOverviewStats } from '../../../api/knowledge';
import type { DocumentItem } from '../../../types';
import {
  DEFAULT_LABEL_MAP,
  GRAPH_QUALITY_FLAG_LABELS,
  parseQualityFlags,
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
  relation_count?: number;
  relation_issue_count?: number;
  related_node_count?: number;
};

export type NodeReviewJumpSection = 'related_nodes' | 'relations';

const AI_VERDICT_LABEL: Record<string, string> = {
  approve: 'AI 建议通过',
  reject: 'AI 建议拒绝',
  uncertain: 'AI 存疑',
};

export function buildNodeTableColumns({
  labelToNameMap,
  docMap,
  diseaseStatsMap,
  openSourceView,
  openNodeDrawer,
  openPanorama,
  openResolveExamBasis,
  executeSync,
  handleDeleteNode,
}: {
  labelToNameMap: Record<string, string>;
  docMap: Record<string, DocumentItem>;
  diseaseStatsMap?: Record<string, DiseaseOverviewStats>;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  openNodeDrawer: (row: NodeTableRow, section?: NodeReviewJumpSection) => void;
  openPanorama?: (row: NodeTableRow) => void;
  openResolveExamBasis: (row: NodeTableRow) => void;
  executeSync: (nodeIds?: string[]) => void;
  handleDeleteNode: (node: NodeTableRow) => void;
}): ColumnsType<NodeTableRow> {
  return [
    {
      title: '实体名称',
      dataIndex: 'name',
      ellipsis: true,
      render: (v: string, r) => {
        const conflictCount = Object.keys(r.conflicts || {}).length;
        return (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
            <Typography.Text strong style={{ fontSize: 13.5, color: '#0f172a' }} ellipsis={{ tooltip: v }}>
              {v}
            </Typography.Text>
            {conflictCount > 0 && (
              <Tooltip title={`多篇文档存在 ${conflictCount} 项属性差异，点「审核」可对比选用`}>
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
      width: 92,
      render: (v: string) => (
        <span className="tpl-pill">{labelToNameMap[v] || DEFAULT_LABEL_MAP[v] || v || '—'}</span>
      ),
    },
    {
      title: '标准编码',
      width: 108,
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
      title: '状态',
      width: 82,
      render: (_, r) => {
        const aiNote = r.ai_verdict
            ? `${AI_VERDICT_LABEL[r.ai_verdict] || r.ai_verdict}${r.ai_reason ? `：${r.ai_reason}` : ''}`
            : '';
        if (r.status === 'rejected') {
          return (
              <Tooltip title="已被驳回，不再出现在实例列表；在「已驳回」视图里可以撤销驳回">
              <span className="tpl-meta-item" style={{ color: '#b91c1c', fontSize: 13 }}>
                <span className="tpl-dot tpl-dot-err" />
                <span>已驳回</span>
              </span>
              </Tooltip>
          );
        }
        if (r.status === 'pending') {
          return (
              <Tooltip title={aiNote || '待确认：补上字典码或关系后可确认，也可以在「待处理」里批量确认；尚未同步'}>
              <span className="tpl-meta-item" style={{ color: '#b45309', fontSize: 13 }}>
                <span className="tpl-dot tpl-dot-warn" />
                <span>待确认</span>
              </span>
              </Tooltip>
          );
        }
        if (r.is_synced) {
          return (
              <Tooltip title={aiNote || '已同步到 CDSS 业务库'}>
              <span className="tpl-meta-item" style={{ color: '#0e7490', fontSize: 13 }}>
                <span className="tpl-dot tpl-dot-ok" />
                <span>已同步</span>
              </span>
              </Tooltip>
          );
        }
        return (
            <Tooltip title={aiNote || '尚未同步到 CDSS，点「同步」可直接确认并推送'}>
            <span className="tpl-meta-item" style={{ color: '#64748b', fontSize: 13 }}>
              <span className="tpl-dot tpl-dot-muted" />
              <span>待同步</span>
            </span>
            </Tooltip>
        );
      },
    },
    {
      title: '可信度',
      width: 88,
      sorter: (a, b) => storedScore(a) - storedScore(b),
      render: (_, r) => {
        const score = storedScore(r);
        const detail = scoreDetail(r);
        const flags = parseQualityFlags(r.quality_flags);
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
      title: '节点 / 关系',
      width: 122,
      align: 'right' as const,
      render: (_, row) => {
        const dStats = diseaseStatsMap?.[row.id];
        const nodeCount = row.related_node_count;
        const relCount = row.relation_count;
        const issueCount = row.relation_issue_count ?? 0;
        const linkStyle = { padding: 0, fontSize: 13, height: 22 };

        let tip: string | null = null;
        if (dStats) {
          const hops = dStats.hop2plus_nodes;
          const extras = [
            dStats.standards_count > 0 ? `${dStats.standards_count} 标准` : '',
            dStats.rules_count > 0 ? `${dStats.rules_count} 规则` : ''
          ].filter(Boolean).join('、');
          tip = `全景子图：${dStats.total_nodes} 节点${hops > 0 ? `（${hops} 个多跳）` : ''}、${dStats.total_edges} 条关系${extras ? `、${extras}` : ''}；点数字进入对应审核页签`;
        }

        const counts = (
          <Space size={2} wrap style={{ justifyContent: 'flex-end' }}>
            <Button
              type="link"
              size="small"
              disabled={!nodeCount}
              style={linkStyle}
              onClick={(e) => {
                e.stopPropagation();
                openNodeDrawer(row, 'related_nodes');
              }}
            >
              节点 {nodeCount ?? '—'}
            </Button>
            <span style={{ color: '#cbd5e1', fontSize: 12 }}>·</span>
            <Button
              type="link"
              size="small"
              disabled={!relCount}
              style={linkStyle}
              onClick={(e) => {
                e.stopPropagation();
                openNodeDrawer(row, 'relations');
              }}
            >
              关系 {relCount ?? '—'}
            </Button>
          </Space>
        );

        return (
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 4 }}>
            {tip ? <Tooltip title={tip}>{counts}</Tooltip> : counts}
            {!dStats && issueCount > 0 && (
              <Tooltip title={`含 ${issueCount} 条标记问题的关系`}>
                <span className="tpl-pill tpl-pill-warn" style={{ fontSize: 11, padding: '0 6px' }}>
                  {issueCount}问题
                </span>
              </Tooltip>
            )}
          </div>
        );
      },
    },
    {
      title: '来源文档',
      dataIndex: 'doc_id',
      ellipsis: true,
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
                <Typography.Text style={{ fontSize: 13, color: '#475569', maxWidth: 102 }} ellipsis>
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
      width: 202,
      fixed: 'right',
      align: 'center' as const,
      render: (_, row) => {
        const isDisease = String(row.label || '').toLowerCase() === 'disease';
        const canResolveBasis = row.label === 'ExamBasis' && !row.dict_term_code;
        // 已驳回的条目不能审核或同步，只能删除或撤销驳回
        const rejected = row.status === 'rejected';
        return (
          <Space size={2} wrap style={{ whiteSpace: 'nowrap' }}>
            {!rejected && (
              <>
                {isDisease && openPanorama && (
                  <Button
                    type="link"
                    size="small"
                    icon={<DeploymentUnitOutlined />}
                    style={{ paddingInline: 4, fontWeight: 500 }}
                    onClick={(e) => {
                      e.stopPropagation();
                      openPanorama(row);
                    }}
                  >
                    图谱
                  </Button>
                )}
                <Button
                  type="link"
                  size="small"
                  style={{ paddingInline: 4 }}
                  onClick={(e) => {
                    e.stopPropagation();
                    openNodeDrawer(row);
                  }}
                >
                  审核
                </Button>
                {canResolveBasis && (
                  <Button
                    type="link"
                    size="small"
                    style={{ paddingInline: 4 }}
                    onClick={(e) => {
                      e.stopPropagation();
                      openResolveExamBasis(row);
                    }}
                  >
                    补字典
                  </Button>
                )}
                <Popconfirm
                  title={`同步「${row.name}」到 CDSS？`}
                  description="将直接确认并同步该节点、关联关系，以及对应病种的依据标准与组合规则"
                  okText="同步"
                  cancelText="取消"
                  onConfirm={() => executeSync([row.id])}
                >
                  <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={(e) => e.stopPropagation()}>
                    同步
                  </Button>
                </Popconfirm>
              </>
            )}
            <Popconfirm
              title={`删除节点「${row.name}」？`}
              description="将同时清理关联关系与向量索引"
              okText="删除"
              okType="danger"
              cancelText="取消"
              onConfirm={() => handleDeleteNode(row)}
            >
              <Button danger type="link" size="small" style={{ paddingInline: 4 }} onClick={(e) => e.stopPropagation()}>
                删除
              </Button>
            </Popconfirm>
          </Space>
        );
      },
    },
  ];
}
