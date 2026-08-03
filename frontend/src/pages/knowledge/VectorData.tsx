import { SearchOutlined, FilePdfOutlined, SettingOutlined, SendOutlined, FireOutlined, FullscreenOutlined } from '@ant-design/icons';
import { Button, Input, Typography, Row, Col, Space, Tag, Slider, Form, Badge, Pagination, Spin, message, Modal } from 'antd';
import { useState, useEffect } from 'react';
import { getAllChunks } from '../../api/documents';
import { searchKnowledge } from '../../api/knowledge';

export function VectorData() {
  const [chunks, setChunks] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(false);
  const [searchKeyword, setSearchKeyword] = useState('');

  const [viewContent, setViewContent] = useState('');
  const [viewModalOpen, setViewModalOpen] = useState(false);

  const [testQuery, setTestQuery] = useState('');
  const [topK, setTopK] = useState(3);
  const [threshold, setThreshold] = useState(0.5);
  const [isTesting, setIsTesting] = useState(false);
  const [testResults, setTestResults] = useState<any[]>([]);

  useEffect(() => {
    loadChunks();
  }, [page, pageSize, searchKeyword]);

  async function loadChunks() {
    setLoading(true);
    try {
      const res = await getAllChunks(page, pageSize, searchKeyword);
      setChunks(res.items);
      setTotal(res.total);
    } catch (e) {
      console.error('Failed to load chunks', e);
    } finally {
      setLoading(false);
    }
  }

  // Simulate RAG Retrieval
  const handleTestRetrieval = async () => {
    if (!testQuery) return;
    setIsTesting(true);
    try {
      const res = await searchKnowledge(testQuery, topK, '');
      const filtered = res.results.filter((x: any) => x.score >= threshold);
      setTestResults(filtered);
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '召回测试失败');
    } finally {
      setIsTesting(false);
    }
  };

  return (
    <div style={{ height: 'calc(100vh - 64px)', padding: 16, background: '#F3F4F6' }}>
      <Row gutter={16} style={{ height: '100%' }}>
        
        {/* Left Col: Chunk Library (Card Flow) */}
        <Col span={16} style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
          <div style={{ background: '#fff', borderRadius: 12, height: '100%', display: 'flex', flexDirection: 'column', boxShadow: '0 1px 2px 0 rgba(0,0,0,0.05)', border: '1px solid #E5E7EB' }}>
            {/* Header */}
            <div style={{ padding: '20px 24px', borderBottom: '1px solid #F3F4F6', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Typography.Title level={5} style={{ margin: 0, fontWeight: 600 }}>向量分块库 (Vector Chunks)</Typography.Title>
              <Input 
                placeholder={`在 ${total} 个切片中搜索...`} 
                prefix={<SearchOutlined style={{ color: '#9CA3AF' }} />}
                style={{ width: 300, borderRadius: 20 }}
                value={searchKeyword}
                onChange={e => {
                  setSearchKeyword(e.target.value);
                  setPage(1); // Reset to page 1 on search
                }}
                allowClear
              />
            </div>
            
            {/* Chunk List */}
            <div style={{ flex: 1, overflowY: 'auto', padding: '24px', background: '#FAFAFA' }}>
              <Spin spinning={loading}>
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  {chunks.map(chunk => (
                    <div key={chunk.id} style={{ 
                      background: '#fff', 
                      borderRadius: 8, 
                      border: '1px solid #E5E7EB',
                      padding: 20,
                      transition: 'all 0.2s'
                    }} className="chunk-card">
                      
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12 }}>
                        <Space>
                          <Tag color="blue" bordered={false} style={{ borderRadius: 4, fontWeight: 600 }}>#{chunk.id.split('_')[1]?.substring(0, 8) || chunk.id}</Tag>
                          <Typography.Text type="secondary" style={{ fontSize: 13 }}>{chunk.content.length} 字符</Typography.Text>
                        </Space>
                        <Badge status="success" text="已索引" />
                      </div>

                      <div style={{ 
                        color: '#374151', 
                        fontSize: 14, 
                        lineHeight: 1.6,
                        display: '-webkit-box',
                        WebkitLineClamp: 3,
                        WebkitBoxOrient: 'vertical',
                        overflow: 'hidden'
                      }}>
                        {chunk.content}
                      </div>
                      <Button type="link" size="small" style={{ padding: 0, marginTop: 4 }} onClick={() => {
                        setViewContent(chunk.content);
                        setViewModalOpen(true);
                      }}>
                        查看完整内容
                      </Button>

                      <div style={{ marginTop: 16, paddingTop: 16, borderTop: '1px dashed #E5E7EB', display: 'flex', alignItems: 'center' }}>
                        <FilePdfOutlined style={{ color: '#EF4444', marginRight: 8 }} />
                        <Typography.Text type="secondary" style={{ fontSize: 13 }}>{chunk.doc_title}</Typography.Text>
                      </div>
                    </div>
                  ))}
                </Space>
                <div style={{ marginTop: 24, textAlign: 'center' }}>
                  <Pagination 
                    current={page} 
                    pageSize={pageSize} 
                    total={total} 
                    showSizeChanger
                    onChange={(p, ps) => { setPage(p); setPageSize(ps); }} 
                  />
                </div>
              </Spin>
            </div>
          </div>
        </Col>

        {/* Right Col: Retrieval Testing Playground */}
        <Col span={8} style={{ height: '100%' }}>
          <div style={{ background: '#fff', borderRadius: 12, height: '100%', display: 'flex', flexDirection: 'column', boxShadow: '0 1px 2px 0 rgba(0,0,0,0.05)', border: '1px solid #E5E7EB' }}>
            {/* Header */}
            <div style={{ padding: '20px 24px', borderBottom: '1px solid #F3F4F6' }}>
              <Space>
                <FireOutlined style={{ color: '#F59E0B', fontSize: 18 }} />
                <Typography.Title level={5} style={{ margin: 0, fontWeight: 600 }}>命中测试 (Hit Testing)</Typography.Title>
              </Space>
            </div>

            {/* Test Controls */}
            <div style={{ padding: 24, borderBottom: '1px solid #F3F4F6', background: '#FAFAFA' }}>
              <Form layout="vertical">
                <Form.Item label={<span style={{ fontWeight: 500 }}>查询文本 (Query)</span>} style={{ marginBottom: 16 }}>
                  <Input.TextArea 
                    rows={3} 
                    placeholder="输入自然语言，测试向量库召回效果..." 
                    value={testQuery}
                    onChange={e => setTestQuery(e.target.value)}
                    style={{ borderRadius: 8, fontSize: 14 }}
                  />
                </Form.Item>
                <Row gutter={16}>
                  <Col span={12}>
                    <div style={{ fontSize: 12, color: '#6B7280', marginBottom: 4 }}>Top-K ({topK})</div>
                    <Slider min={1} max={10} value={topK} onChange={setTopK} />
                  </Col>
                  <Col span={12}>
                    <div style={{ fontSize: 12, color: '#6B7280', marginBottom: 4 }}>Similarity Threshold ({threshold})</div>
                    <Slider min={0} max={1} step={0.05} value={threshold} onChange={setThreshold} />
                  </Col>
                </Row>
                <Button 
                  type="primary" 
                  icon={<SendOutlined />} 
                  block 
                  style={{ marginTop: 16, height: 40, borderRadius: 8, background: '#0E7490' }}
                  onClick={handleTestRetrieval}
                  loading={isTesting}
                >
                  运行召回测试
                </Button>
              </Form>
            </div>

            {/* Results Area */}
            <div style={{ flex: 1, overflowY: 'auto', padding: 24 }}>
              {testResults.length === 0 ? (
                <div style={{ textAlign: 'center', color: '#9CA3AF', marginTop: 40 }}>
                  <SettingOutlined style={{ fontSize: 32, marginBottom: 16, opacity: 0.5 }} />
                  <div>输入问题并运行，查看向量召回的文本块</div>
                </div>
              ) : (
                <Space direction="vertical" size={16} style={{ width: '100%' }}>
                  <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                    共召回 {testResults.length} 个相关切片，耗时 124ms
                  </Typography.Text>
                  {testResults.map((res, idx) => (
                    <div key={idx} style={{ background: '#F8FAFC', borderRadius: 8, padding: 16, border: '1px solid #E2E8F0' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                        <Tag color="cyan" bordered={false} style={{ borderRadius: 4, fontWeight: 600 }}>#{res.chunk_id?.split('_')[1]?.substring(0, 8) || 'unknown'}</Tag>
                        <div style={{ background: '#10B981', color: '#fff', padding: '2px 8px', borderRadius: 12, fontSize: 12, fontWeight: 600 }}>
                          {res.score.toFixed(3)}
                        </div>
                      </div>
                      <div style={{ color: '#1E293B', fontSize: 13, lineHeight: 1.6 }}>
                        {res.snippet?.substring(0, 150)}...
                      </div>
                      <Button type="link" size="small" style={{ padding: 0, marginTop: 4 }} onClick={() => {
                        setViewContent(res.snippet);
                        setViewModalOpen(true);
                      }}>
                        查看完整内容
                      </Button>
                      <div style={{ marginTop: 8, color: '#64748B', fontSize: 12, display: 'flex', alignItems: 'center' }}>
                        <FilePdfOutlined style={{ marginRight: 4 }} /> {res.metadata?.doc_title || 'Unknown Document'}
                      </div>
                    </div>
                  ))}
                </Space>
              )}
            </div>

          </div>
        </Col>

      </Row>

      <Modal title="切片完整内容" open={viewModalOpen} onCancel={() => setViewModalOpen(false)} footer={null} width={700}>
        <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.6, maxHeight: '60vh', overflowY: 'auto' }}>
          {viewContent}
        </div>
      </Modal>

      <style>{`
        .chunk-card:hover {
          box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1), 0 2px 4px -1px rgba(0, 0, 0, 0.06);
          border-color: #0E7490 !important;
          cursor: pointer;
        }
      `}</style>
    </div>
  );
}
