import { useEffect, useMemo, useState } from 'react';
import {
  Alert, Button, Drawer, Dropdown, Input, List, Progress, Segmented, Space, Spin, Tag, Tooltip, Typography,
} from 'antd';
import type { MenuProps } from 'antd';
import {
  CheckCircleOutlined, DownOutlined, ExclamationCircleOutlined, FilePdfOutlined, FileTextOutlined,
  InfoCircleOutlined, ReloadOutlined, SearchOutlined,
} from '@ant-design/icons';
import { getChunks, getDocument, documentSourceUrl, type ParseOptions } from '../api/documents';
import type { ChunkItem, DocumentItem } from '../types';
import {
  dedupeBlockingReasons, extractionSummary, formatCharCount, formatPercent, getChunkExclusionReason,
  getChunkPageLabel, isChunkExcluded, isTableChunk, parseStatus, summarizeQuality,
} from '../utils/documentQuality';

type Props = {
  document: DocumentItem | null;
  open: boolean;
  initialTab: string;
  onClose: () => void;
  onReparse?: (docId: string, options?: ParseOptions) => void;
};

type ChunkScope = 'all' | 'eligible' | 'excluded';

export function DocumentDetails({ document, open, initialTab, onClose, onReparse }: Props) {
  const [detail, setDetail] = useState<DocumentItem | null>(null);
  const [chunks, setChunks] = useState<ChunkItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [expandedChunkIds, setExpandedChunkIds] = useState<Record<string, boolean>>({});
  const [chunkScope, setChunkScope] = useState<ChunkScope>('all');
  const [chunkKeyword, setChunkKeyword] = useState('');
  const [attempt, setAttempt] = useState(0);

  const isQualityView = initialTab === 'quality';

  useEffect(() => {
    if (!open || !document) return;
    setExpandedChunkIds({});
    setChunkScope('all');
    setChunkKeyword('');
  }, [open, document?.id, initialTab]);

  useEffect(() => {
    if (!open || !document) return;
    let active = true;
    setLoading(true);
    setError(false);
    setDetail(null);
    setChunks([]);
    Promise.all([getDocument(document.id), getChunks(document.id)])
      .then(([doc, items]) => { if (active) { setDetail(doc); setChunks(items); } })
      .catch(() => { if (active) setError(true); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [open, document?.id, document?.status, document?.updated_at, document?.chunk_count, attempt]);

  const doc = detail || document;
  const quality = detail?.parse_quality;
  const summary = doc ? extractionSummary(doc) : null;
  const status = parseStatus(doc?.status || 'uploaded');
  const metrics = useMemo(() => (detail ? summarizeQuality(detail, chunks) : null), [detail, chunks]);

  const issues = quality?.issues || [];
  const reasons = dedupeBlockingReasons(doc);
  const isPdf = Boolean(doc?.filename?.toLowerCase().endsWith('.pdf'));

  const sourceLink = (page?: number | null, label?: string) => doc && (
    <Typography.Link href={documentSourceUrl(doc.id, isPdf ? page : undefined)} target="_blank" rel="noopener noreferrer">
      {label || (isPdf && page ? `打开原文第 ${page} 页` : (isPdf ? '打开原文' : '下载原文'))}
    </Typography.Link>
  );

  const reparseMenuItems: MenuProps['items'] = doc && onReparse ? [
    {
      key: 'auto',
      label: '重新解析（忽略缓存）',
      onClick: () => onReparse(doc.id, { force: true, mode: 'auto' }),
    },
    ...(isPdf ? [
      {
        key: 'docling',
        label: '版面引擎重解析（Docling）',
        onClick: () => onReparse(doc.id, { force: true, mode: 'docling' }),
      },
      {
        key: 'force_ocr',
        label: '强制全文 OCR 重扫',
        onClick: () => onReparse(doc.id, { force: true, mode: 'force_ocr' }),
      },
    ] : []),
  ] : [];

  const toggleExpand = (id: string) => {
    setExpandedChunkIds(prev => ({ ...prev, [id]: !prev[id] }));
  };

  const filteredChunks = useMemo(() => {
    const kw = chunkKeyword.trim().toLowerCase();
    return chunks.filter(chunk => {
      if (chunkScope === 'eligible' && isChunkExcluded(chunk)) return false;
      if (chunkScope === 'excluded' && !isChunkExcluded(chunk)) return false;
      if (kw) {
        const inContent = (chunk.content || '').toLowerCase().includes(kw);
        const inSection = (chunk.section_title || '').toLowerCase().includes(kw);
        if (!inContent && !inSection) return false;
      }
      return true;
    });
  }, [chunks, chunkScope, chunkKeyword]);

  const qualityContent = detail && metrics && (
    <Space orientation="vertical" style={{ width: '100%' }} size="middle">
      <Alert
        showIcon
        type={summary?.blocked ? 'error' : (summary?.partial || quality?.needs_review ? 'warning' : 'success')}
        message={summary?.text}
        description={
          `总分块 ${metrics.totalChunks} 个`
          + `${metrics.sourcePages ? `，原文 ${metrics.sourcePages} 页` : ''}`
          + `${metrics.coverageRatio !== null ? `（页覆盖率 ${formatPercent(metrics.coverageRatio)}）` : ''}。`
          + '解析完成表示已产出文本与结构，实际抽取范围由原文依据校验决定。'
        }
      />

      {['parsed', 'indexing', 'indexed'].includes(detail.status) && (
        <div className="doc-quality-metrics">
          <div className="doc-quality-card">
            <span className="doc-quality-label">原文页覆盖</span>
            <strong className="doc-quality-value">
              {!metrics.isPaginated
                ? '流式文档'
                : metrics.sourcePages
                  ? `${metrics.processedPages ?? metrics.sourcePages} / ${metrics.sourcePages} 页`
                  : '未记录'}
            </strong>
            <div className="doc-quality-sub">
              {!metrics.isPaginated ? (
                <Typography.Text type="secondary">无固定分页</Typography.Text>
              ) : metrics.droppedPages.length > 0 ? (
                <Tag color="red">缺/失败页：{metrics.droppedPages.join('、')}</Tag>
              ) : (
                <Typography.Text type="secondary">
                  {metrics.coverageRatio !== null ? `覆盖率 ${formatPercent(metrics.coverageRatio)}` : '完整解析'}
                </Typography.Text>
              )}
            </div>
          </div>

          <div className="doc-quality-card">
            <span className="doc-quality-label">可抽取切片</span>
            <strong className="doc-quality-value">
              {metrics.eligibleCount} / {metrics.totalChunks}
            </strong>
            <div className="doc-quality-sub">
              <Progress
                percent={metrics.eligiblePercent}
                size="small"
                strokeColor={summary?.blocked ? '#cf1322' : metrics.excludedCount > 0 ? '#d97706' : '#0e7490'}
                format={p => `${p}%`}
              />
              {metrics.eligibleCharRatio !== null && !summary?.blocked && metrics.excludedCount > 0 && (
                <Typography.Text type="secondary" style={{ fontSize: 11, display: 'block', marginTop: 2 }}>
                  正文字符可用率 {formatPercent(metrics.eligibleCharRatio)}
                </Typography.Text>
              )}
            </div>
          </div>

          <div className="doc-quality-card">
            <span className="doc-quality-label">文档结构</span>
            <strong className="doc-quality-value">
              {metrics.tableCount} 表格
              {metrics.textBlockCount !== null ? ` · ${metrics.textBlockCount} 文本块` : ''}
            </strong>
            <div className="doc-quality-sub">
              <Space size={4} wrap>
                {metrics.flatTableCount > 0 ? (
                  <Tag color="orange">{metrics.flatTableCount} 个表格待恢复行列</Tag>
                ) : metrics.tableIssueCount > 0 ? (
                  <Tag color="orange">{metrics.tableIssueCount} 项表格异常待复核</Tag>
                ) : (
                  <Typography.Text type="secondary">
                    {metrics.tableCount > 0 ? '表格结构校验通过' : '纯文本/无表格文档'}
                  </Typography.Text>
                )}
                {metrics.embeddedImageCount > 0 && (
                  <Tag color="blue">含 {metrics.embeddedImageCount} 处内嵌图片</Tag>
                )}
                {metrics.nestedTableCount > 0 && (
                  <Tag color="orange">含 {metrics.nestedTableCount} 处嵌套表</Tag>
                )}
                {metrics.tableRecoveryCandidateCount > 0 && (
                  <Tag color="purple">{metrics.tableRecoveryCandidateCount} 份 AI 候选表</Tag>
                )}
              </Space>
            </div>
          </div>

          <div className="doc-quality-card">
            <span className="doc-quality-label">
              文本可读性{' '}
              <Tooltip title="反映文本提取完整性与乱码情况；不代表医学语义准确度，最终抽取仍以原文依据校验为准">
                <InfoCircleOutlined style={{ fontSize: 12 }} />
              </Tooltip>
            </span>
            <strong className="doc-quality-value">{formatCharCount(metrics.charCount)}</strong>
            <div className="doc-quality-sub">
              <Space size={4} wrap>
                {metrics.garbledRatio !== null && (
                  <Tag color={metrics.garbledRatio > 0.01 ? 'orange' : 'green'}>
                    {metrics.garbledRatio === 0 ? '无乱码' : `乱码 ${formatPercent(metrics.garbledRatio)}`}
                  </Tag>
                )}
                {metrics.puaCharCount > 0 && (
                  <Tag color="orange">私有区字形 {metrics.puaCharCount} 处</Tag>
                )}
                {metrics.emptyPageRatio !== null && metrics.emptyPageRatio > 0 && (
                  <Tag color="orange">空页 {formatPercent(metrics.emptyPageRatio)}</Tag>
                )}
                {metrics.imageHeavyPages.length > 0 && (
                  <Tag color="blue">重图页：{metrics.imageHeavyPages.join('、')}</Tag>
                )}
                {metrics.garbledRatio === null && metrics.imageHeavyPages.length === 0 && (
                  <Typography.Text type="secondary">基础文本正常</Typography.Text>
                )}
              </Space>
            </div>
          </div>
        </div>
      )}

      {detail.error && <Alert type="error" showIcon message="解析失败原因" description={detail.error} />}
      {reasons.length > 0 && (
        <Alert
          type="warning"
          showIcon
          message="抽取限制原因"
          description={<ul style={{ paddingLeft: 20, margin: 0 }}>{reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
        />
      )}

      {metrics.excludedChunks.length > 0 && (
        <div className="doc-quality-section">
          <div className="doc-quality-section-head">
            <Space size={8} wrap>
              <Typography.Title level={5} style={{ margin: 0 }}>
                未参与抽取的切片（{metrics.excludedChunks.length}）
              </Typography.Title>
              {metrics.affectedPages.length > 0 && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  涉及页码：第 {metrics.affectedPages.join('、')} 页
                </Typography.Text>
              )}
            </Space>
          </div>
          <List
            size="small"
            bordered
            dataSource={metrics.excludedChunks}
            renderItem={chunk => {
              const pageLabel = getChunkPageLabel(chunk);
              const expanded = Boolean(expandedChunkIds[chunk.id]);
              const rawCandidate = chunk.metadata?.table_recovery_candidate;
              const candidateMatrix = Array.isArray(rawCandidate) && rawCandidate.every(Array.isArray)
                ? (rawCandidate as string[][])
                : null;
              return (
                <List.Item>
                  <div style={{ width: '100%' }}>
                    <div className="doc-quality-item-head">
                      <Space size={6} wrap>
                        <Tag>#{chunk.chunk_index}</Tag>
                        {isTableChunk(chunk) ? <Tag color="purple">表格</Tag> : <Tag color="default">正文</Tag>}
                        {candidateMatrix && <Tag color="geekblue">含 AI 候选表格</Tag>}
                        {pageLabel && <Tag color="cyan">{pageLabel}</Tag>}
                        {chunk.section_title && (
                          <Typography.Text strong style={{ fontSize: 13 }}>{chunk.section_title}</Typography.Text>
                        )}
                      </Space>
                      <Space size={8}>
                        <Button
                          size="small"
                          type="link"
                          style={{ padding: 0 }}
                          onClick={() => toggleExpand(chunk.id)}
                        >
                          {expanded ? '收起内容' : '展开全文'}
                        </Button>
                        {isPdf && chunk.page_no && sourceLink(chunk.page_no, `原文第 ${chunk.page_no} 页`)}
                      </Space>
                    </div>
                    <div style={{ marginTop: 6 }}>
                      <Tag icon={<ExclamationCircleOutlined />} color="orange" style={{ whiteSpace: 'normal', height: 'auto' }}>
                        {getChunkExclusionReason(chunk)}
                      </Tag>
                    </div>
                    {expanded ? (
                      <>
                        <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8, marginBottom: 0, fontSize: 13 }}>
                          {chunk.content}
                        </Typography.Paragraph>
                        {candidateMatrix && candidateMatrix.length > 0 && (
                          <div style={{ marginTop: 10, padding: 8, background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 6, overflowX: 'auto' }}>
                            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 6 }}>
                              AI 表格行列候选预览（仅供参考，需对照原页核对）：
                            </Typography.Text>
                            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                              <tbody>
                                {candidateMatrix.map((row, ri) => (
                                  <tr key={ri} style={{ background: ri === 0 ? '#eef2ff' : undefined }}>
                                    {row.map((cell, ci) => (
                                      <td key={ci} style={{ border: '1px solid #cbd5e1', padding: '4px 6px', whiteSpace: 'pre-wrap' }}>
                                        {cell}
                                      </td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </>
                    ) : (
                      <Typography.Text type="secondary" className="clamp-text" style={{ marginTop: 6, fontSize: 12 }}>
                        {chunk.content}
                      </Typography.Text>
                    )}
                  </div>
                </List.Item>
              );
            }}
          />
          <Typography.Text type="secondary" style={{ fontSize: 12, marginTop: 8, display: 'block' }}>
            说明：隔离切片仍完整保留在分块库中（可用于检索与人工核对），仅在自动抽取时跳过以防图表/跨栏错位内容污染知识图谱。
          </Typography.Text>
        </div>
      )}

      <div className="doc-quality-section">
        <Typography.Title level={5} style={{ margin: '0 0 8px' }}>
          结构解析诊断{issues.length > 0 ? `（${issues.length}）` : ''}
        </Typography.Title>
        {issues.length > 0 ? (
          <List
            size="small"
            bordered
            dataSource={issues}
            renderItem={issue => (
              <List.Item>
                <Space orientation="vertical" style={{ width: '100%' }} size={4}>
                  <Typography.Text>{issue.page_no ? `第 ${issue.page_no} 页：` : ''}{issue.message}</Typography.Text>
                  <Space>{sourceLink(issue.page_no)}</Space>
                </Space>
              </List.Item>
            )}
          />
        ) : (
          <div className="doc-quality-ok-box">
            <CheckCircleOutlined style={{ color: '#0e7490', marginRight: 8 }} />
            <Typography.Text type="secondary">
              {metrics.excludedChunks.length > 0
                ? '未检测到表格破损、乱码或漏页等结构性解析异常；上方隔离切片为原文依据校验的保守保护。'
                : quality?.needs_review
                  ? '该解析结果标记为待复核，建议对照原文关键表格或重新解析。'
                  : '解析结构完整，未发现表格破损、乱码或漏页问题，全部切片均可参与抽取。'}
            </Typography.Text>
          </div>
        )}
      </div>
    </Space>
  );

  const chunksContent = detail && metrics && (
    <Space orientation="vertical" style={{ width: '100%' }} size="middle">
      <div className="doc-chunks-toolbar">
        {metrics.excludedChunks.length > 0 ? (
          <Segmented
            value={chunkScope}
            onChange={v => setChunkScope(v as ChunkScope)}
            options={[
              { label: `全部 (${chunks.length})`, value: 'all' },
              { label: `可抽取 (${chunks.length - metrics.excludedChunks.length})`, value: 'eligible' },
              { label: `未参与抽取 (${metrics.excludedChunks.length})`, value: 'excluded' },
            ]}
          />
        ) : (
          <Typography.Text type="secondary">解析分块数：{chunks.length}</Typography.Text>
        )}
        <Input
          allowClear
          size="small"
          prefix={<SearchOutlined />}
          placeholder="搜索切片正文或章节标题"
          value={chunkKeyword}
          onChange={e => setChunkKeyword(e.target.value)}
          style={{ width: 240 }}
        />
      </div>

      <List
        dataSource={filteredChunks}
        locale={{ emptyText: chunkKeyword || chunkScope !== 'all' ? '当前筛选条件下无匹配分块' : '暂无分块' }}
        renderItem={item => {
          const excluded = isChunkExcluded(item);
          const pageLabel = getChunkPageLabel(item);
          return (
            <List.Item className={excluded ? 'doc-chunk-excluded' : undefined}>
              <div style={{ width: '100%' }}>
                <div className="doc-quality-item-head">
                  <Space wrap size={6}>
                    <Tag>#{item.chunk_index}</Tag>
                    {isTableChunk(item) && <Tag color="purple">表格</Tag>}
                    {pageLabel && <Tag color="cyan">{pageLabel}</Tag>}
                    {excluded ? (
                      <Tooltip title={getChunkExclusionReason(item)}>
                        <Tag color="orange">未参与抽取</Tag>
                      </Tooltip>
                    ) : (
                      <Tag color="green">可抽取</Tag>
                    )}
                    {item.section_title && (
                      <Typography.Text type="secondary">{item.section_title}</Typography.Text>
                    )}
                  </Space>
                  {item.page_no && sourceLink(item.page_no, `原文第 ${item.page_no} 页`)}
                </div>
                {excluded && (
                  <Typography.Text type="warning" style={{ fontSize: 12, display: 'block', marginTop: 6 }}>
                    隔离原因：{getChunkExclusionReason(item)}
                  </Typography.Text>
                )}
                <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8, marginBottom: 0 }}>
                  {item.content}
                </Typography.Paragraph>
              </div>
            </List.Item>
          );
        }}
      />
    </Space>
  );

  return (
    <Drawer
      title={
        <Space size={8} wrap>
          <span>{`${isQualityView ? '解析质量' : '文档分块'} · ${doc?.filename || ''}`}</span>
          {isQualityView && <Tag color={status.color} style={{ marginInlineEnd: 0 }}>{status.text}</Tag>}
        </Space>
      }
      extra={
        <Space size={10}>
          {doc && (
            <Button
              size="small"
              icon={isPdf ? <FilePdfOutlined /> : <FileTextOutlined />}
              href={documentSourceUrl(doc.id)}
              target="_blank"
              rel="noopener noreferrer"
            >
              {isPdf ? '打开原文' : '下载原文'}
            </Button>
          )}
          {isQualityView && doc && onReparse && (
            isPdf ? (
              <Dropdown menu={{ items: reparseMenuItems }} trigger={['click']} disabled={doc.status === 'parsing'}>
                <Button size="small" icon={<ReloadOutlined />} disabled={doc.status === 'parsing'}>
                  重新解析 <DownOutlined />
                </Button>
              </Dropdown>
            ) : (
              <Button
                size="small"
                icon={<ReloadOutlined />}
                disabled={doc.status === 'parsing'}
                onClick={() => onReparse(doc.id, { force: true, mode: 'auto' })}
              >
                重新解析
              </Button>
            )
          )}
        </Space>
      }
      width={900}
      zIndex={1200}
      open={open}
      onClose={onClose}
    >
      {error ? (
        <Alert
          type="error"
          showIcon
          message="文档详情加载失败"
          action={<Button onClick={() => setAttempt(v => v + 1)}>重试</Button>}
        />
      ) : (
        <Spin spinning={loading}>
          {detail && (isQualityView ? qualityContent : chunksContent)}
        </Spin>
      )}
    </Drawer>
  );
}
