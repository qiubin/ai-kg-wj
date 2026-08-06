import { DeleteOutlined, EyeOutlined, ReloadOutlined, UploadOutlined, BuildOutlined, MoreOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { Button, Drawer, List, message, Modal, Space, Table, Tag, Typography, Upload, Form, Select, Input, Dropdown } from 'antd';
import type { MenuProps } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useState } from 'react';
import { deleteDocument, getChunks, listDocuments, parseDocument, uploadDocument } from '../api/documents';
import { extractKnowledge, listKnowledgeTemplates, KnowledgeTemplate } from '../api/knowledge';
import type { ChunkItem, DocumentItem } from '../types';

const statusColor: Record<string, string> = {
  uploaded: 'blue',
  parsing: 'processing',
  parsed: 'cyan',
  indexing: 'processing',
  indexed: 'green',
  failed: 'red'
};

export function Documents() {
  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [chunks, setChunks] = useState<ChunkItem[]>([]);
  const [drawerOpen, setDrawerOpen] = useState(false);
  
  // Extraction Modal State
  const [extractModalOpen, setExtractModalOpen] = useState(false);
  const [extractingDoc, setExtractingDoc] = useState<DocumentItem | null>(null);
  const [knowledgeTemplates, setKnowledgeTemplates] = useState<KnowledgeTemplate[]>([]);
  const [graphTemplates, setGraphTemplates] = useState<KnowledgeTemplate[]>([]);
  const [form] = Form.useForm();

  async function refresh() {
    setLoading(true);
    try {
      setDocs(await listDocuments());
    } finally {
      setLoading(false);
    }
  }

  async function fetchTemplates() {
    try {
      const [kt, gt] = await Promise.all([
        listKnowledgeTemplates('knowledge'),
        listKnowledgeTemplates('graph')
      ]);
      setKnowledgeTemplates(kt);
      setGraphTemplates(gt);
    } catch (e) {
      console.error('加载模板失败', e);
    }
  }

  useEffect(() => {
    refresh();
    fetchTemplates();
  }, []);

  async function handleUpload(file: File) {
    setLoading(true);
    try {
      await uploadDocument(file);
      message.success('上传成功');
      await refresh();
    } catch (error: any) {
      message.error(error?.response?.data?.detail || '上传失败');
    } finally {
      setLoading(false);
    }
    return false;
  }

  async function handleParse(docId: string) {
    setLoading(true);
    try {
      message.loading({ content: '正在解析文档...', key: 'parse' });
      await parseDocument(docId);
      message.success({ content: '解析完成！', key: 'parse' });
      await refresh();
    } catch (error: any) {
      message.error({ content: error?.response?.data?.detail || '解析失败', key: 'parse' });
      await refresh();
    } finally {
      setLoading(false);
    }
  }

  async function viewChunks(docId: string) {
    setChunks(await getChunks(docId));
    setDrawerOpen(true);
  }

  async function remove(docId: string) {
    Modal.confirm({
      title: '确认删除该文档？',
      content: '会同时删除该文档的切片、向量索引、知识条目、图谱节点与关系。',
      okText: '确认删除',
      okType: 'danger',
      cancelText: '取消',
      onOk: async () => {
        const res = await deleteDocument(docId);
        const c = res?.data?.cascade;
        const detail = c ? `（清理 ${c.deleted_knowledge_items} 知识 / ${c.deleted_kg_nodes} 节点 / ${c.deleted_kg_relationships} 关系 / ${c.deleted_vectors} 向量）` : '';
        message.success(`删除成功 ${detail}`.trim());
        await refresh();
      }
    });
  }

  // Extraction handling
  function openExtractModal(record: DocumentItem) {
    setExtractingDoc(record);
    form.resetFields();
    setExtractModalOpen(true);
  }

  async function handleExtractSubmit() {
    if (!extractingDoc) return;
    try {
      const values = await form.validateFields();
      if (!values.knowledge_template_id && !values.graph_template_id) {
        message.error('请至少选择一种抽取模板（知识结构或图谱节点）');
        return;
      }
      setLoading(true);
      
      // Auto-parse if needed
      if (extractingDoc.status !== 'parsed' && extractingDoc.status !== 'indexed') {
        message.loading({ content: '正在自动解析文档...', key: 'extract_process' });
        await parseDocument(extractingDoc.id);
      }

      message.loading({ content: '正在提交抽取任务...', key: 'extract_process' });
      await extractKnowledge({
        doc_id: extractingDoc.id,
        knowledge_template_id: values.knowledge_template_id,
        graph_template_id: values.graph_template_id,
        knowledge_type: '9999'  // 单类型模板场景下不被消费；后端 schema 默认值
      });
      message.success({ content: '知识+图谱抽取任务已提交，请到「知识资产库」查看结果', key: 'extract_process' });
      setExtractModalOpen(false);
      await refresh();
    } catch (error: any) {
      message.error({ content: error?.response?.data?.detail || '抽取失败', key: 'extract_process' });
    } finally {
      setLoading(false);
    }
  }

  const columns: ColumnsType<DocumentItem> = [
    { title: '文件名', dataIndex: 'filename' },
    { title: '状态', dataIndex: 'status', render: (v) => <Tag color={statusColor[v] || 'default'}>{v}</Tag> },
    { title: '分块数', dataIndex: 'chunk_count', width: 90 },
    { title: '更新时间', dataIndex: 'updated_at', width: 190 },
    {
      title: '操作',
      width: 200,
      render: (_, record) => {
        const moreItems: MenuProps['items'] = [
          {
            key: 'view',
            icon: <EyeOutlined />,
            label: '查看切片',
            onClick: () => viewChunks(record.id)
          },
          {
            key: 'delete',
            icon: <DeleteOutlined />,
            label: '删除',
            danger: true,
            onClick: () => remove(record.id)
          }
        ];

        return (
          <Space>
            {/* 隐藏单独的解析按钮 
            <Button
              icon={<PlayCircleOutlined />}
              onClick={() => handleParse(record.id)}
            >
              解析
            </Button>
            */}
            <Button
              type="primary"
              style={{ background: '#722ed1', borderColor: '#722ed1' }}
              icon={<BuildOutlined />}
              onClick={() => openExtractModal(record)}
            >
              ✨ 抽取
            </Button>
            <Dropdown menu={{ items: moreItems }} placement="bottomRight">
              <Button type="text" icon={<MoreOutlined />} />
            </Dropdown>
          </Space>
        );
      }
    }
  ];

  return (
    <div>
      <Space style={{ marginBottom: 16 }}>
        <Upload beforeUpload={handleUpload} showUploadList={false}>
          <Button icon={<UploadOutlined />}>上传文档</Button>
        </Upload>
        <Button icon={<ReloadOutlined />} onClick={refresh}>刷新</Button>
      </Space>
      <Table rowKey="id" loading={loading} columns={columns} dataSource={docs} />
      
      <Drawer title="文档切片查看" width={760} open={drawerOpen} onClose={() => setDrawerOpen(false)}>
        <List
          dataSource={chunks}
          renderItem={(item) => (
            <List.Item>
              <div>
                <Typography.Text type="secondary">
                  #{item.chunk_index} {item.section_title ? `｜${item.section_title}` : ''} {item.page_no ? `｜第 ${item.page_no} 页` : ''}
                </Typography.Text>
                <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginTop: 8 }}>{item.content}</Typography.Paragraph>
              </div>
            </List.Item>
          )}
        />
      </Drawer>

      <Modal
        title="✨ 配置知识+图谱抽取任务"
        open={extractModalOpen}
        onOk={handleExtractSubmit}
        onCancel={() => setExtractModalOpen(false)}
        confirmLoading={loading}
        okText="开始抽取"
      >
        <div style={{ marginBottom: 24 }}>
          <Typography.Text type="secondary">当前目标文档：</Typography.Text>
          <Typography.Text strong style={{ marginLeft: 8 }}>{extractingDoc?.filename}</Typography.Text>
        </div>
        <Form form={form} layout="vertical">
          <Form.Item name="knowledge_template_id" label="请选择知识结构模板（可选）">
            <Select placeholder="请选择结构化知识模板" allowClear>
              {knowledgeTemplates.map(t => <Select.Option key={t.id} value={t.id}>{t.name}</Select.Option>)}
            </Select>
          </Form.Item>
          <Form.Item name="graph_template_id" label="请选择图谱节点模板（可选）">
            <Select placeholder="请选择图谱点边关系模板" allowClear>
              {graphTemplates.map(t => <Select.Option key={t.id} value={t.id}>{t.name}</Select.Option>)}
            </Select>
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
