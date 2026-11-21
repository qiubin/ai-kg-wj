import { ArrowLeftOutlined, EditOutlined, EyeOutlined } from '@ant-design/icons';
import { Button, Space, Table, Tag, Typography } from 'antd';
import { tableDetailColumn } from '../../../components/TableDetails';
import { stripModelSuffix, type PageModel, type PropertyItem } from './modelUtils';
import { TemplatePreviewChart } from './TemplatePreviewChart';

interface TemplateDetailViewProps {
  selectedTemplate: any;
  pageModel: PageModel | null;
  groupBreadcrumb: string;
  previewOpen: boolean;
  onTogglePreview: () => void;
  onBack: () => void;
  onEditFullNode: () => void;
  onEditItem: (idx: number, propType: 'property' | 'relation') => void;
}

export function TemplateDetailView({
  selectedTemplate,
  pageModel,
  groupBreadcrumb,
  previewOpen,
  onTogglePreview,
  onBack,
  onEditFullNode,
  onEditItem,
}: TemplateDetailViewProps) {
  return (
    <div style={{ background: '#fff', margin: -16, padding: 16, minHeight: '100vh' }}>
      <div style={{ background: '#fff', borderRadius: 8, boxShadow: '0 2px 8px rgba(0,0,0,0.05)', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <div style={{ padding: '12px 16px', borderBottom: '1px solid #f0f0f0' }}>
          <Space>
            <Button size="small" icon={<ArrowLeftOutlined />} onClick={onBack}>返回模型列表</Button>
            <Typography.Text type="secondary">
              图谱知识模板 / {groupBreadcrumb}
            </Typography.Text>
          </Space>
        </div>
        <div>
          <div style={{ padding: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <Space>
                <Typography.Title level={5} style={{ margin: 0 }}>{stripModelSuffix(selectedTemplate.name)}</Typography.Title>
                <Tag bordered={false} color="blue">{pageModel?.code}</Tag>
                <Typography.Text type="secondary">{pageModel?.parentName || '根类'}</Typography.Text>
              </Space>
              <Space>
                <Button icon={<EyeOutlined />} onClick={onTogglePreview}>
                  {previewOpen ? '收起图形' : '图形预览'}
                </Button>
                <Button icon={<EditOutlined />} onClick={onEditFullNode}>编辑模型与关系</Button>
              </Space>
            </div>
              {previewOpen && (
                <TemplatePreviewChart
                  selectedTemplate={selectedTemplate}
                  pageModel={pageModel}
                  onEditFullNode={onEditFullNode}
                  onEditItem={onEditItem}
                />
              )}
              <Typography.Text strong>节点类</Typography.Text>
              <Table
                size="small" rowKey="code" style={{ margin: '8px 0 16px' }} pagination={false}
                columns={[
                  { title: '类编码', dataIndex: 'code', width: 160 },
                  { title: '类名', dataIndex: 'name' },
                  { title: '属性数', width: 80, render: (_: unknown, r: PageModel) => r.properties.length },
                  { title: '上级类', dataIndex: 'parentName', width: 140, render: (v: string) => v || '—' },
                  tableDetailColumn<PageModel>({
                    label: '属性',
                    title: row => '节点类属性 · ' + row.name,
                    available: row => row.properties.length > 0,
                    content: row => (
                      <Space wrap size={[8, 4]}>
                        {row.properties.map(p => (
                          <Tag key={p.code} bordered={false}>{p.name}（{p.code}）</Tag>
                        ))}
                      </Space>
                    ),
                  }),
                ]}
                dataSource={pageModel ? [pageModel] : []}
              />
              <Typography.Text strong>关系（起点均为本类）</Typography.Text>
              <Table
                size="small" rowKey="code" style={{ marginTop: 8 }} pagination={{ pageSize: 10, showSizeChanger: false }}
                columns={[
                  { title: '关系名', dataIndex: 'name' },
                  { title: '编码', dataIndex: 'code', width: 200 },
                  { title: '目标类', dataIndex: 'targetClassCode', width: 160 },
                  { title: '关系属性', width: 90, render: (_: unknown, r: PropertyItem) => r.rel_properties?.length || '—' },
                  tableDetailColumn<PropertyItem>({
                    label: '属性',
                    title: row => '关系属性 · ' + row.name,
                    available: row => Boolean(row.rel_properties?.length),
                    content: row => (
                      <Space wrap size={[8, 4]}>
                        {row.rel_properties?.map((p, i) => (
                          <Tag key={i} bordered={false}>{p.name}（{p.code}）</Tag>
                        ))}
                      </Space>
                    ),
                  }),
                ]}
                dataSource={(pageModel?.relations || []).map(r => ({ ...r, key: r.code }))}
              />
            </div>
          </div>
        </div>
    </div>
  );
}
