import { CloudUploadOutlined, DeleteOutlined, FileTextOutlined } from '@ant-design/icons';
import { Badge, Button, Popconfirm, Space, Tag, Tooltip, Typography } from 'antd';
import type { DocumentItem } from '../../../types';
import {
  CatPill,
  formatTime,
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

export function buildNodeTableColumns({
  labelToNameMap,
  docMap,
  relationsByNodeName,
  openSourceView,
  openNodeDrawer,
  showAiScope,
  executeSync,
  handleDeleteNode,
}: {
  labelToNameMap: Record<string, string>;
  docMap: Record<string, DocumentItem>;
  relationsByNodeName: Record<string, any[]>;
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  openNodeDrawer: (row: MergeNodeRow) => void;
  showAiScope: (rows: MergeNodeRow[], title?: string) => void;
  executeSync: (nodeIds?: string[]) => void;
  handleDeleteNode: (node: any) => void;
}) {
  return [
    {
      title: '同步状态',
      width: 100,
      render: (_: any, r: any) => (
        r.is_synced ? (
          <Tag color="blue" bordered={false} style={{ borderRadius: 99 }}>已同步</Tag>
        ) : (
          <Tag color="default" bordered={false} style={{ borderRadius: 99 }}>未同步</Tag>
        )
      ),
    },
    {
      title: '实体名称',
      dataIndex: 'name',
      width: 170,
      ellipsis: true,
      render: (v: string) => <Typography.Text strong style={{ fontSize: 14 }}>{v}</Typography.Text>,
    },
    {
      title: '编号',
      width: 140,
      ellipsis: true,
      render: (_: unknown, row: unknown) => {
        // 字典标准编码（Oracle 字典 AC 匹配）优先；模板属性 code/icd10 兜底。
        const r = row as {
          dict_term_code?: string;
          dict_name?: string;
          dict_code?: string;
          properties?: Record<string, unknown>;
        };
        const propStr = (key: string): string => {
          const v = r.properties?.[key];
          return typeof v === 'string' ? v.trim() : '';
        };
        const dictCode = typeof r.dict_term_code === 'string' ? r.dict_term_code.trim() : '';
        const code = dictCode || propStr('code') || propStr('icd10');
        if (!code) {
          return <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>;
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
            <Tag
              bordered={false}
              style={{
                borderRadius: 6,
                fontFamily: 'monospace',
                fontSize: 12,
                color: fromDict ? '#0E7490' : '#64748B',
                background: fromDict ? '#ECFEFF' : '#F1F5F9',
                border: `1px solid ${fromDict ? '#A5F3FC' : '#E2E8F0'}`,
                maxWidth: '100%',
              }}
            >
              {code}
            </Tag>
          </Tooltip>
        );
      },
    },
    {
      title: '类别',
      dataIndex: 'label',
      width: 120,
      render: (v: string) => <CatPill value={v || ''} labelMap={labelToNameMap} />,
    },
    {
      title: (
        <Tooltip title={<div style={{ fontSize: 12, lineHeight: 1.8 }}><div><b>溯源：这些信息是从原文哪里抄来的？</b></div><div>系统把每个属性值拿回原文逐字找——<b>找得到</b> = 照抄原文某句话；<b>找不到</b> = AI 整理归纳的（多数是正常的规范化改写，也可能有错），机器分不出哪种，标出来请人把关。</div><div>「证据 x/y」= y 个已填属性中 x 个能在原文找到原句。绿 = 照抄原文；黄/红 = 整理归纳的多，建议抽查。</div></div>}>
          <span>溯源 ℹ️</span>
        </Tooltip>
      ),
      width: 130,
      render: (_: unknown, r: { evidence_json?: string; properties?: Record<string, unknown>; doc_id: string }) => {
        // 属性证据覆盖：已对齐属性数 / 已填充属性数。无属性且无实体
        // 出处显示 —；有属性显示「证据 x/y」胶囊；点击跳实体出处原文。
        let evDoc: { mention?: { quote?: string; page_no?: number; section?: string; chunk_index?: number }; properties?: Record<string, unknown> } = {};
        try {
          const parsed: unknown = JSON.parse(r.evidence_json || '');
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            evDoc = parsed as typeof evDoc;
          }
        } catch { evDoc = {}; }
        const filled = Object.values(r.properties || {}).filter(v => String(v ?? '').trim()).length;
        const grounded = evDoc.properties ? Object.keys(evDoc.properties).length : 0;
        const mention = evDoc.mention;
        const mentionQuote = typeof mention?.quote === 'string' ? mention.quote : '';
        const hasMention = mentionQuote.trim().length > 0;
        if (filled === 0) {
          return hasMention ? (
            <Tooltip title={<div style={{ fontSize: 12 }}>无属性，仅实体出处；点击查看原文<div style={{ opacity: 0.7, marginTop: 2 }}>{mentionQuote.slice(0, 40)}</div></div>}>
              <span
                role="button"
                tabIndex={0}
                style={{ cursor: 'pointer' }}
                onClick={() => openSourceView(
                  r.doc_id,
                  typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                  mentionQuote,
                  typeof mention?.page_no === 'number' ? mention.page_no : undefined,
                  typeof mention?.section === 'string' ? mention.section : undefined,
                )}
              >
                <FileTextOutlined style={{ color: '#0E7490', fontSize: 14 }} />
              </span>
            </Tooltip>
          ) : <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>;
        }
        const ratio = grounded / filled;
        const color = ratio >= 0.99 ? '#10B981' : ratio >= 0.5 ? '#F59E0B' : '#EF4444';
        return (
          <Tooltip title={
            <div style={{ fontSize: 12 }}>
              <div>已填 {filled} 个属性：{grounded} 个照抄原文{filled - grounded > 0 ? `，${filled - grounded} 个是 AI 整理归纳的（建议点开原文核对是否正确）` : '，全部照抄原文'}</div>
              {hasMention && <div style={{ marginTop: 2 }}>实体出处：{mentionQuote.slice(0, 40)}…</div>}
              <div style={{ opacity: 0.7, marginTop: 2 }}>点击查看原文</div>
            </div>
          }>
            <span
              role="button"
              tabIndex={0}
              onClick={() => hasMention && openSourceView(
                r.doc_id,
                typeof mention?.chunk_index === 'number' ? mention.chunk_index : undefined,
                mentionQuote,
                typeof mention?.page_no === 'number' ? mention.page_no : undefined,
                typeof mention?.section === 'string' ? mention.section : undefined,
              )}
              style={{ cursor: hasMention ? 'pointer' : 'default' }}
            >
              <Tag bordered={false} style={{ borderRadius: 99, color, borderColor: color, fontWeight: 600, fontSize: 11, marginInlineEnd: 0 }}>
                证据 {grounded}/{filled}
              </Tag>
              {hasMention && <FileTextOutlined style={{ color: '#0E7490', fontSize: 13, marginLeft: 4 }} />}
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: (
        <Tooltip title={<div style={{ fontSize: 12, lineHeight: 1.8 }}><div><b>质量分：这条抽取结果有多可信？</b></div><div>只看抽取时拿到了什么，<b>不看</b>有没有连上关系——挂没挂上看左边状态列。</div><div>· 身份 25：名称 15 + 标准编码 10</div><div>· 内容 15：模板必填属性的填充率（无必填属性的类按不适用处理）</div><div>· 证据 25：有没有原文出处引句</div><div>分低 = 抽得虚，建议点开审查核对；分数不影响是否入图。</div></div>}>
          <span>抽取可信度 ℹ️</span>
        </Tooltip>
      ),
      width: 130,
      sorter: (a: any, b: any) => storedScore(a) - storedScore(b),
      render: (_: any, r: any) => {
        const score = storedScore(r);
        const detail = scoreDetail(r);
        const flags: string[] = Array.isArray(r.quality_flags)
          ? r.quality_flags
          : (() => { try { return JSON.parse(r.quality_flags || '[]'); } catch { return []; } })();
        const flagText = flags.map(f => GRAPH_QUALITY_FLAG_LABELS[f] || f).join('；');
        const color = score >= 60 ? '#10B981' : score >= 30 ? '#F59E0B' : '#EF4444';
        const bg = score >= 60 ? '#ECFDF5' : score >= 30 ? '#FFFBEB' : '#FEF2F2';
        const border = score >= 60 ? '#A7F3D0' : score >= 30 ? '#FDE68A' : '#FECACA';
        const tier = score >= 60 ? '可信' : score >= 30 ? '待补' : '缺依据';

        return (
          <Tooltip
            title={
              <div style={{ fontSize: 12, lineHeight: 1.6 }}>
                <div style={{ fontWeight: 600, marginBottom: 4 }}>抽取可信度：{score}%（{tier}）</div>
                {detail ? (
                  <>
                    <div>• 身份 {Math.round((detail.identity ?? 0) * 100)}/100：{flags.includes('no_code') ? '只有名称，无标准编码' : '名称 + 标准编码'}</div>
                    <div>
                      • 内容 {detail.content === null || detail.content === undefined
                        ? '不适用（该类模板无必填属性）'
                        : `${detail.content_filled ?? 0}/${detail.content_expected ?? 0} 项必填属性（${Math.round(detail.content * 100)}%）`}
                    </div>
                    <div>• 证据 {Math.round((detail.evidence ?? 0) * 100)}/100：{flags.includes('no_evidence') ? '无原文出处' : '有原文引句'}</div>
                  </>
                ) : (
                  <div style={{ opacity: 0.8 }}>历史数据未记录分项，重新抽取后可见</div>
                )}
                {flagText && <div style={{ color: '#FCA5A5', marginTop: 4 }}>⚠️ {flagText}</div>}
                <div style={{ opacity: 0.7, marginTop: 4 }}>分数只表示抽取可信度，不决定是否入图</div>
              </div>
            }
          >
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                padding: '2px 10px',
                borderRadius: 99,
                background: bg,
                border: `1px solid ${border}`,
                color: color,
                fontWeight: 600,
                fontSize: 12,
                cursor: 'default',
              }}
            >
              <span style={{ width: 6, height: 6, borderRadius: '50%', background: color }} />
              {score}%
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: '源文档',
      dataIndex: 'doc_id',
      ellipsis: true,
      width: 200,
      render: (docId: string) => {
        const doc = docMap[docId];
        return doc ? (
          <Tooltip title={doc.filename}>
            <Space size={6}>
              <FileTextOutlined style={{ color: '#0E7490' }} />
              <Typography.Text style={{ fontSize: 13 }}>{doc.filename}</Typography.Text>
            </Space>
          </Tooltip>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{docId}</Typography.Text>
        );
      },
    },
    {
      title: '关系数',
      width: 85,
      render: (_: any, r: any) => <Badge count={(relationsByNodeName[r.name] || []).length} color="#0E7490" />,
    },
    {
      title: '提取时间',
      dataIndex: 'created_at',
      width: 155,
      render: (v: string) => <span style={{ color: '#64748B', fontSize: 12 }}>{formatTime(v)}</span>,
    },
    {
      title: '操作',
      width: 250,
      fixed: 'right' as const,
      render: (_: unknown, record: unknown) => {
        // antd 从 dataSource 推断的行类型不含 id/name/label；运行时行具备
        // 这些字段，按最小形状断言（MergeNodeRow）。
        const row = record as MergeNodeRow;
        return (
        <Space size={2}>
          <Button
            type="link"
            size="small"
            onClick={() => openNodeDrawer(row)}
          >
            审查
          </Button>
          <Button
            type="link"
            size="small"
            title="核对这条节点及其原文依据"
            onClick={() => showAiScope([row])}
          >
            AI 审核
          </Button>
          <Popconfirm
            title={`同步节点 [${row.name}] 到业务库？`}
            description="将同步该节点及其关联关系写入业务库（zycdss.neo4j_node / neo4j_relationship）"
            okText="同步"
            cancelText="取消"
            onConfirm={() => executeSync([row.id])}
          >
            <Button type="link" size="small" icon={<CloudUploadOutlined />} style={{ color: '#0E7490' }}>
              同步
            </Button>
          </Popconfirm>
          <Popconfirm
            title={`删除节点 [${row.name}]?`}
            description="将同时清理所有关联关系与向量索引"
            okText="删除"
            okType="danger"
            cancelText="取消"
            onConfirm={() => handleDeleteNode(row)}
          >
            <Button danger type="link" size="small" icon={<DeleteOutlined />}>删除</Button>
          </Popconfirm>
        </Space>
        );
      },
    },
  ];
}
