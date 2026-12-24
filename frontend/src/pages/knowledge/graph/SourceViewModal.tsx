import { FileTextOutlined } from '@ant-design/icons';
import { Empty, Modal, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { getChunks } from '../../../api/documents';

interface SourceChunk {
  chunk_index: number;
  content: string;
  page_no?: number | null;
  section_title?: string | null;
}

interface SourceViewState {
  open: boolean;
  loading: boolean;
  docId: string;
  chunkIndex?: number;
  quote: string;
  page?: number;
  section?: string;
  context: SourceChunk[];
}

// 溯源原文查看（RAG 式）：doc chunks + 当前证据 chunk 前后文 + 引句高亮
export function useSourceView() {
  const [sourceView, setSourceView] = useState<SourceViewState>({ open: false, loading: false, docId: '', quote: '', context: [] });

  const openSourceView = async (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => {
    setSourceView({ open: true, loading: true, docId, chunkIndex, quote, page, section, context: [] });
    try {
      const allChunks = await getChunks(docId);
      const idx = allChunks.findIndex(c => c.chunk_index === chunkIndex);
      // 命中 chunk 居中，前后各 1 个作上下文；找不到（chunk 已重建或存量
      // mention 无 chunk_index）就按首个内容包含引句的 chunk 兜底，并把
      // 实际锚点回写 chunkIndex，让 Modal 的锚点样式与高亮正常生效。
      const norm = (s: string) => s.replace(/\s+/g, '');
      const probe = quote ? norm(quote).slice(0, 30) : '';
      const anchor = idx >= 0 ? idx : allChunks.findIndex(c => probe && norm(c.content).includes(probe));
      const effective = anchor >= 0 ? allChunks[anchor].chunk_index : undefined;
      let start = Math.max(0, (anchor >= 0 ? anchor : 0) - 2);
      let end = Math.min(allChunks.length, (anchor >= 0 ? anchor : 0) + 3);
      if (anchor >= 0) {
        const anchorSection = allChunks[anchor].section_title;
        let s = anchor;
        while (s > 0 && allChunks[s - 1].section_title === anchorSection && (anchor - (s - 1)) < 4) s -= 1;
        let e = anchor;
        while (e + 1 < allChunks.length && allChunks[e + 1].section_title === anchorSection && ((e + 1) - anchor) < 3) e += 1;
        start = Math.max(0, Math.min(start, s));
        end = Math.min(allChunks.length, Math.max(end, e + 1));
      }
      setSourceView(prev => ({ ...prev, loading: false, chunkIndex: effective, context: allChunks.slice(start, end).map(c => ({
        chunk_index: c.chunk_index, content: c.content, page_no: c.page_no, section_title: c.section_title,
      })) }));
    } catch {
      setSourceView(prev => ({ ...prev, loading: false, context: [] }));
    }
  };

  return { sourceView, setSourceView, openSourceView };
}

export function SourceViewModal({ sourceView, setSourceView }: {
  sourceView: SourceViewState;
  setSourceView: React.Dispatch<React.SetStateAction<SourceViewState>>;
}) {
  return (
    <Modal
      open={sourceView.open}
      zIndex={1250}
      onCancel={() => setSourceView(prev => ({ ...prev, open: false }))}
      footer={null}
      width={720}
      title={
        <Space size={8}>
          <FileTextOutlined style={{ color: '#0E7490' }} />
          <span>溯源原文</span>
          {sourceView.page ? <Tag bordered={false} color="cyan" style={{ borderRadius: 99 }}>第 {sourceView.page} 页</Tag> : null}
          {sourceView.section ? <Tag bordered={false} style={{ borderRadius: 99 }}>{sourceView.section}</Tag> : null}
        </Space>
      }
    >
      {sourceView.loading ? (
        <div style={{ padding: 32, textAlign: 'center', color: '#94A3B8' }}>加载原文中…</div>
      ) : sourceView.context.length === 0 ? (
        <Empty description="未找到原文切片（文档可能已重新解析，请重新抽取）" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {sourceView.context.map(chunk => {
            const isAnchor = chunk.chunk_index === sourceView.chunkIndex;
            return (
              <div
                key={chunk.chunk_index}
                style={{
                  background: isAnchor ? '#F0FDFA' : '#F8FAFC',
                  border: `1px solid ${isAnchor ? '#99F6E4' : '#E2E8F0'}`,
                  borderRadius: 8,
                  padding: '10px 14px',
                }}
              >
                <Space size={6} wrap style={{ marginBottom: 4 }}>
                  <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                    {isAnchor ? '证据所在段落' : '上下文'}
                  </Typography.Text>
                  {chunk.page_no ? <Tag bordered={false} style={{ fontSize: 11, borderRadius: 99, padding: '0 6px' }}>第 {chunk.page_no} 页</Tag> : null}
                  {chunk.section_title ? <Typography.Text type="secondary" style={{ fontSize: 11 }}>{chunk.section_title}</Typography.Text> : null}
                </Space>
                <div style={{ fontSize: 13, lineHeight: 1.8, color: '#0F172A', whiteSpace: 'pre-wrap' }}>
                  {(() => {
                    // 空格归一化定位：解析期 chunk 与证据 quote 的空白差异
                    // （换行/全半角空格）会让裸 indexOf 落空；归一化后按
                    // 首段定位，再把归一化偏移映射回原文区间高亮。
                    if (!sourceView.quote) return chunk.content;
                    const norm = (s: string) => s.replace(/\s+/g, '');
                    const contentN = norm(chunk.content);
                    const quoteN = norm(sourceView.quote);
                    const probe = quoteN.slice(0, Math.min(30, quoteN.length));
                    const posN = contentN.indexOf(probe);
                    if (posN < 0) return chunk.content;
                    let count = -1, start = -1, end = -1;
                    for (let i = 0; i < chunk.content.length; i++) {
                      if (/\s/.test(chunk.content[i])) continue;
                      count++;
                      if (count === posN) start = i;
                      if (count === posN + quoteN.length - 1) { end = i + 1; break; }
                    }
                    if (start < 0 || end < 0) return chunk.content;
                    return (
                      <>
                        {chunk.content.slice(0, start)}
                        <mark style={{ background: '#FEF08A', padding: '0 2px', borderRadius: 3 }}>{chunk.content.slice(start, end)}</mark>
                        {chunk.content.slice(end)}
                      </>
                    );
                  })()}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}
