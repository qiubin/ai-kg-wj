import { Button, Card, Col, Divider, Input, Layout, Row, Space, Table, Typography, message } from 'antd';
import { useEffect, useState } from 'react';
import { executeQuery, getTables, QueryResult, TableInfo } from '../api/dbExplorer';

const { Content, Sider } = Layout;
const { Title, Text, Paragraph } = Typography;

const TABLE_DESCRIPTIONS: Record<string, string> = {
  documents: '文档记录表，存储上传的文档基本信息及解析状态。',
  chunks: '文档切片表，存储文档解析分块后的段落文本及位置。',
  eval_cases: '评估用例表，存储预期的问答对及关键词，用于评测。',
  query_logs: '查询日志表，存储用户提问及模型回答和引用的分块。',
  knowledge_templates: '知识模板表，定义抽取所用的实体、关系及属性结构。',
  knowledge_items: '知识实例表，存储从文档中抽取出的具体知识记录。',
  knowledge_sections: '知识目录表，存储知识实例对应的长文本块内容。',
  knowledge_properties: '知识属性表，存储知识实例的短文本属性键值对。',
  prompt_configs: '全局提示词配置表，存储系统各类抽取的默认Prompt。',
  sys_configs: '系统配置表，存储LLM模型API及路由参数。'
};

export function DatabaseExplorer() {
  const [tables, setTables] = useState<TableInfo[]>([]);
  const [selectedTable, setSelectedTable] = useState<TableInfo | null>(null);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<QueryResult | null>(null);

  useEffect(() => {
    fetchTables();
  }, []);

  const fetchTables = async () => {
    try {
      const data = await getTables();
      setTables(data.tables || []);
    } catch (err) {
      message.error('获取表结构失败');
    }
  };

  const handleRunQuery = async () => {
    if (!query.trim()) {
      message.warning('请输入 SQL 语句');
      return;
    }
    setLoading(true);
    setResult(null);
    try {
      const res = await executeQuery(query);
      setResult(res);
      message.success('查询执行成功');
    } catch (err: any) {
      message.error(err?.response?.data?.detail || '执行失败');
    } finally {
      setLoading(false);
    }
  };

  const handleTableClick = (table: TableInfo) => {
    setSelectedTable(table);
    setQuery(`SELECT * FROM ${table.name} LIMIT 100;`);
  };

  const columns = result?.columns?.map(col => ({
    title: col,
    dataIndex: col,
    key: col,
    render: (text: any) => {
      if (typeof text === 'object') {
        return JSON.stringify(text);
      }
      return String(text ?? '');
    }
  }));

  return (
    <Layout style={{ background: 'transparent', height: '100%', minHeight: 600 }}>
      <Sider width={320} style={{ background: '#fff', padding: 16, overflowY: 'auto', borderRight: '1px solid #f0f0f0' }}>
        <Title level={4}>数据表说明</Title>
        <Paragraph type="secondary" style={{ fontSize: 13 }}>点击表名生成查询语句，并可查看详细建表结构。</Paragraph>
        <Space direction="vertical" style={{ width: '100%' }}>
          {tables.map(table => (
            <Card
              key={table.name}
              size="small"
              hoverable
              onClick={() => handleTableClick(table)}
              style={{ borderColor: selectedTable?.name === table.name ? '#1890ff' : '#f0f0f0' }}
            >
              <div style={{ display: 'flex', flexDirection: 'column' }}>
                <Text strong>{table.name}</Text>
                <Text type="secondary" style={{ fontSize: 12, marginTop: 4 }}>
                  {TABLE_DESCRIPTIONS[table.name] || '暂无表功能说明'}
                </Text>
              </div>
            </Card>
          ))}
        </Space>
      </Sider>
      
      <Content style={{ padding: '0 24px', display: 'flex', flexDirection: 'column' }}>
        <Card title="SQL 查询" style={{ marginBottom: 16 }}>
          <Input.TextArea
            value={query}
            onChange={e => setQuery(e.target.value)}
            rows={5}
            placeholder="输入 SQL 语句 (例如: SELECT * FROM documents LIMIT 10)"
            style={{ fontFamily: 'monospace' }}
          />
          <div style={{ marginTop: 12, textAlign: 'right' }}>
            <Button type="primary" onClick={handleRunQuery} loading={loading}>
              运行查询
            </Button>
          </div>
        </Card>

        {selectedTable && (
          <Card title={`表结构: ${selectedTable.name}`} size="small" style={{ marginBottom: 16 }}>
            <pre style={{ margin: 0, padding: 12, background: '#f5f5f5', borderRadius: 4, overflowX: 'auto', fontSize: 13 }}>
              {selectedTable.schema}
            </pre>
          </Card>
        )}

        <Card title="查询结果" style={{ flex: 1, overflow: 'hidden', display: 'flex', flexDirection: 'column' }} bodyStyle={{ flex: 1, overflow: 'auto', padding: 0 }}>
          {result ? (
            result.columns && result.data ? (
              <Table
                dataSource={result.data}
                columns={columns}
                rowKey={(_, index) => String(index)}
                pagination={{ defaultPageSize: 10, showSizeChanger: true }}
                size="small"
                scroll={{ x: 'max-content' }}
              />
            ) : (
              <div style={{ padding: 24 }}>
                <Text type="success">{result.message}</Text>
                {result.rows_affected !== undefined && (
                  <div style={{ marginTop: 8 }}>影响的行数: {result.rows_affected}</div>
                )}
              </div>
            )
          ) : (
            <div style={{ padding: 48, textAlign: 'center' }}>
              <Text type="secondary">点击“运行查询”查看结果</Text>
            </div>
          )}
        </Card>
      </Content>
    </Layout>
  );
}
