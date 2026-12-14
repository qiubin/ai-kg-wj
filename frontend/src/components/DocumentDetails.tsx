import { useEffect, useState } from 'react';
import { Alert, Button, Drawer, List, Space, Spin, Tag, Typography } from 'antd';
import { getChunks, getDocument, documentSourceUrl } from '../api/documents';
import type { ChunkItem, DocumentItem } from '../types';
import { extractionSummary, parseStatus } from '../utils/documentQuality';

type Props = {
  document: DocumentItem | null;
  open: boolean;
  initialTab: string;
  onClose: () => void;
};

export function DocumentDetails({ document, open, initialTab, onClose }: Props) {
  const [detail, setDetail] = useState<DocumentItem | null>(null);
  const [chunks, setChunks] = useState<ChunkItem[]>([]);
  const [tab, setTab] = useState(initialTab);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [filter, setFilter] = useState<{ page?: number; block?: string } | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!open || !document) return;
    setTab(initialTab);
    setFilter(null);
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
  const related = (chunk: ChunkItem) => !filter || (
    filter.block
      ? chunk.metadata.block_id === filter.block || (Array.isArray(chunk.metadata.block_ids) && chunk.metadata.block_ids.includes(filter.block))
      : chunk.page_no === filter.page || (Array.isArray(chunk.metadata.page_range)
          && Number(chunk.metadata.page_range[0]) <= Number(filter.page) && Number(chunk.metadata.page_range[1]) >= Number(filter.page))
  );
  const issues = quality?.issues || [];
  const reasons = [...new Set([
    ...(quality?.blocking_reasons || []),
    ...(doc?.dropped_pages?.length ? [`缺失第 ${doc.dropped_pages.join('、')} 页`] : []),
  ])];
  const sourceLink = (page?: number | null) => doc && (
    <Typography.Link href={documentSourceUrl(doc.id, page)} target="_blank" rel="noopener noreferrer">
      {page ? `打开原文第 ${page} 页` : '打开原文'}
    </Typography.Link>
  );

  return <Drawer title={`${tab === 'quality' ? '解析质量' : '文档分块'} · ${doc?.filename || ''}`} width={860} zIndex={1200} open={open} onClose={onClose}>
    {error ? <Alert type="error" showIcon message="文档详情加载失败" action={<Button onClick={() => setAttempt(v => v + 1)}>重试</Button>} /> :
      <Spin spinning={loading}>
        {detail && (tab === 'quality' ? <Space orientation="vertical" style={{ width: '100%' }} size="middle">
            <Space><Tag color={status.color}>{status.text}</Tag>{sourceLink()}</Space>
            <Alert showIcon type={summary?.blocked || summary?.partial || quality?.needs_review ? 'warning' : 'success'} message={summary?.text}
              description={`总分块 ${detail.chunk_count} 个${detail.source_page_count ? `，原文 ${detail.source_page_count} 页` : ''}。解析完成表示已产出结果，抽取范围由原文依据校验决定。`} />
            {detail.error && <Alert type="error" message="解析失败原因" description={detail.error} />}
            {reasons.length > 0 && <Alert type="warning" message="抽取限制原因" description={<ul style={{ paddingLeft: 20, margin: 0 }}>{reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>} />}
            <Typography.Title level={5} style={{ margin: 0 }}>问题明细</Typography.Title>
            <List dataSource={issues} locale={{ emptyText: quality?.needs_review ? '该解析结果标记为待复核，暂无详细诊断，请对照原文或重新解析。' : '暂无详细问题记录' }} renderItem={issue => <List.Item>
              <Space orientation="vertical" style={{ width: '100%' }}>
                <Typography.Text>{issue.page_no ? `第 ${issue.page_no} 页：` : ''}{issue.message}</Typography.Text>
                <Space>
                  {(issue.block_id || issue.page_no) && <Button size="small" onClick={() => {
                    setFilter({ page: issue.page_no || undefined, block: issue.block_id });
                    setTab('chunks');
                  }}>查看相关切片</Button>}
                  {sourceLink(issue.page_no)}
                </Space>
              </Space>
            </List.Item>} />
            {summary?.partial && <Typography.Text type="secondary">未参与抽取的切片仍保留，可通过列表分块数查看；若需补全抽取范围，请对照原文检查后重新解析。</Typography.Text>}
          </Space> : <>
            <Typography.Paragraph type="secondary">解析分块数：{detail.chunk_count}</Typography.Paragraph>
            {filter && <Alert style={{ marginBottom: 12 }} type="info" message={`正在查看${filter.block ? '问题关联' : `第 ${filter.page} 页`}切片`} action={<Button size="small" onClick={() => setFilter(null)}>查看全部</Button>} />}
            <List dataSource={chunks.filter(related)} locale={{ emptyText: filter ? '未找到关联分块，请切换到全部分块查看。' : '暂无分块' }} renderItem={item => <List.Item>
              <div style={{ width: '100%' }}>
                <Space wrap>
                  <Typography.Text type="secondary">#{item.chunk_index} {item.section_title ? `｜${item.section_title}` : ''} {item.page_no ? `｜第 ${item.page_no} 页` : ''}</Typography.Text>
                </Space>
                <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8 }}>{item.content}</Typography.Paragraph>
              </div>
            </List.Item>} />
          </>)}
      </Spin>}
  </Drawer>;
}
