import { Alert, Button, Space, Spin, Table, Tag, Typography } from 'antd';
import { Link } from 'react-router-dom';
import type { DiseaseKnowledge, GeneratedRule } from '../../api/knowledge';
import { tableDetailColumn } from '../../components/TableDetails';

export type DiseaseKnowledgeSection = 'related' | 'standards' | 'rules';

const statusLabels = {
  pending: { text: '待审核', color: 'gold' },
  stale: { text: '待重新确认', color: 'orange' },
  active: { text: '已通过', color: 'green' },
  rejected: { text: '不采用', color: 'default' },
};

function ReviewStatus({ status }: { status: GeneratedRule['status'] }) {
  const label = statusLabels[status];
  return <Tag color={label.color}>{label.text}</Tag>;
}

interface Props {
  section: DiseaseKnowledgeSection;
  data: DiseaseKnowledge | null;
  error: string | null;
  documentName: (id?: string | null) => string | undefined;
  labelNames: Record<string, string>;
  openSource: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
}

export function DiseaseKnowledgePanel({ section, data, error, documentName, labelNames, openSource }: Props) {
  if (error) return <Alert type="error" showIcon title="病种知识加载失败" description={error} />;
  if (!data) return <Spin style={{ display: 'block', margin: '24px auto' }} />;

  const pagination = { pageSize: 10, hideOnSinglePage: true };
  if (section === 'related') {
    return (
      <Table
        size="small"
        rowKey="id"
        dataSource={data.related}
        pagination={pagination}
        locale={{ emptyText: '该病种暂无关联实例' }}
        columns={[
          { title: '关联实例', render: (_, row) => (
            <Space size={4} wrap>
              <Typography.Text strong>{row.node_name}</Typography.Text>
              <Tag>{labelNames[row.node_label] || row.node_label}</Tag>
            </Space>
          ) },
          { title: '关系', render: (_, row) => {
            const label = row.relation_name || row.relation_type;
            const direction = row.direction === 'outbound'
              ? `${row.disease_name} → ${row.node_name}`
              : `${row.node_name} → ${row.disease_name}`;
            return (
              <Space orientation="vertical" size={2}>
                {label}
                <Typography.Text type="secondary">{direction}</Typography.Text>
              </Space>
            );
          } },
          { title: '来源文档', render: (_, row) => {
            const { doc_id: docId, evidence } = row;
            const name = documentName(docId) || docId || '—';
            const quote = evidence.quote;
            return docId && quote ? (
              <Button type="link" style={{ padding: 0 }} onClick={() => openSource(
                docId, evidence.chunk_index, quote, evidence.page_no, evidence.section_title,
              )}>
                {name}{evidence.page_no ? ` · 第 ${evidence.page_no} 页` : ''}
              </Button>
            ) : name;
          } },
        ]}
      />
    );
  }

  if (!data.disease_code) {
    return <Alert type="info" showIcon title="请在「基本信息与属性」中补充疾病编码，以关联单项标准和组合规则。" />;
  }

  const manage = (
    <Link to={{ pathname: '/rules', search: new URLSearchParams({
      disease_code: data.disease_code, tab: section,
    }).toString() }}>在规则中心{section === 'rules' ? '审核与试算' : '维护单项标准'}</Link>
  );
  if (section === 'standards') {
    return (
      <Space orientation="vertical" style={{ width: '100%' }}>
        {manage}
        <Table
          size="small"
          rowKey="id"
          dataSource={data.standards}
          pagination={pagination}
          locale={{ emptyText: '该病种暂无单项标准' }}
          columns={[
            { title: '指标', dataIndex: 'item_name' },
            { title: '判定标准', dataIndex: 'judgment_text' },
            { title: '状态', render: (_, row) => <ReviewStatus status={row.status} /> },
            { title: '来源', render: (_, row) => (
              <Space orientation="vertical" size={2}>
                {documentName(row.doc_id) || row.source_name || row.doc_id || '—'}
                {row.evidence_text && <Typography.Text type="secondary">{row.evidence_text}</Typography.Text>}
              </Space>
            ) },
          ]}
        />
      </Space>
    );
  }

  const documentsByEdge = new Map(data.related.map(row => [row.id, row.doc_id]));
  const documentsByStandard = new Map(data.standards.map(row => [row.id, row.doc_id]));
  return (
    <Space orientation="vertical" style={{ width: '100%' }}>
      {manage}
      <Table
        size="small"
        rowKey="id"
        dataSource={data.rules}
        pagination={pagination}
        locale={{ emptyText: '该病种暂无组合规则' }}
        columns={[
          { title: '组合条件', dataIndex: 'condition_text' },
          { title: '状态', render: (_, row) => <ReviewStatus status={row.status} /> },
          { title: '来源', render: (_, row) => {
            const sources = new Set(row.condition.leaves.map(leaf => {
              const id = documentsByEdge.get(leaf.edge_id || '') || documentsByStandard.get(leaf.standard_id || '');
              return documentName(id) || leaf.source_name || id;
            }).filter(Boolean));
            return [...sources].join('、') || documentName(row.doc_id) || row.doc_id || '—';
          } },
          tableDetailColumn<GeneratedRule>({
            label: '依据',
            title: row => `规则依据 · ${row.disease_name}`,
            available: row => row.evidence_texts.length > 0,
            content: row => (
              <ul style={{ margin: 0, paddingInlineStart: 20, lineHeight: 1.7 }}>
                {row.evidence_texts.map((quote, index) => <li key={index}>{quote}</li>)}
              </ul>
            ),
          }),
        ]}
      />
    </Space>
  );
}
