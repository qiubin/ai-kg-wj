import {
  AppstoreOutlined,
  DashboardOutlined,
  SettingOutlined,
  ProfileOutlined,
  DatabaseOutlined,
  NodeIndexOutlined,
  CloudUploadOutlined,
  ShareAltOutlined
} from '@ant-design/icons';
import { Layout, Menu, Typography, Space } from 'antd';
import { Link, Outlet, useLocation } from 'react-router-dom';

const { Header, Sider, Content } = Layout;

// 自定义「知识生产」图标（打开的书本 + 生产齿轮），对应 ts_caid_知识生产 设计
function KnowledgeProductionIcon({ style, className }: { style?: React.CSSProperties; className?: string }) {
  return (
    <svg
      width="1em"
      height="1em"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ display: 'inline-block', verticalAlign: '-0.125em', ...style }}
      className={className}
    >
      {/* 打开的书本 */}
      <path d="M2 5.5C6 4 10 5 12 6.5V19.5C10 18 6 17 2 18.5V5.5Z" />
      <path d="M22 5.5C18 4 14 5 12 6.5V19.5C14 18 18 17 22 18.5V5.5Z" />
      {/* 齿轮叠加底色遮罩 */}
      <circle cx="17" cy="16.5" r="3.8" fill="#ffffff" stroke="none" />
      {/* 齿轮外框与轮廓 */}
      <circle cx="17" cy="16.5" r="2.8" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <circle cx="17" cy="16.5" r="0.9" fill="currentColor" stroke="none" />
      {/* 齿轮齿 */}
      <path d="M17 12.8v0.9M17 19.3v0.9M13.3 16.5h0.9M19.8 16.5h0.9M14.4 13.9l0.6 0.6M19 18.5l0.6 0.6M14.4 19.1l0.6-0.6M19 14.5l0.6-0.6" strokeWidth="1.3" />
    </svg>
  );
}

export function AppLayout() {
  const location = useLocation();
  const pathParts = location.pathname.split('/').filter(Boolean);
  
  const baseKey = pathParts[0] || 'dashboard';
  const selectedKey = pathParts.join('/');
  
  const openKeys = [baseKey];

  return (
    <Layout className="app-shell" style={{ minHeight: '100vh' }}>
      <Sider width={240} theme="light" className="app-sider" style={{ boxShadow: '2px 0 8px 0 rgba(29,35,41,.05)', zIndex: 10 }}>
        <div className="logo" style={{ cursor: 'pointer', background: 'transparent', color: '#0E7490', display: 'flex', alignItems: 'center', gap: 10, padding: '16px 20px' }}>
          <KnowledgeProductionIcon style={{ fontSize: 24 }} />
          <span style={{ fontSize: 18, fontWeight: 800 }}>CDSS知识生产</span>
        </div>
        <Menu
          theme="light"
          mode="inline"
          selectedKeys={[selectedKey, baseKey]}
          defaultOpenKeys={openKeys}
          style={{ borderRight: 0, padding: '0 8px' }}
          items={[
            { key: 'dashboard', icon: <DashboardOutlined />, label: <Link to="/dashboard">仪表盘</Link> },
            
            { key: 'documents', icon: <CloudUploadOutlined />, label: <Link to="/documents">文档管理</Link> },

            { 
              key: 'templates', 
              icon: <AppstoreOutlined />, 
              label: '模板管理',
              children: [
                { key: 'templates/knowledge', icon: <ProfileOutlined />, label: <Link to="/templates/knowledge">知识模板</Link> },
                { key: 'templates/graph', icon: <ShareAltOutlined />, label: <Link to="/templates/graph">图谱模板</Link> }
              ]
            },

            { 
              key: 'knowledge-data', 
              icon: <DatabaseOutlined />, 
              label: '知识资产库',
              children: [
                { key: 'knowledge-data/graph', icon: <NodeIndexOutlined />, label: <Link to="/knowledge-data/graph">图谱节点实例</Link> },
                { key: 'knowledge-data/structured', icon: <DatabaseOutlined />, label: <Link to="/knowledge-data/structured">结构化档案库</Link> }
              ]
            },
            { 
              key: 'settings', 
              icon: <SettingOutlined />, 
              label: '系统设置',
              children: [
                { key: 'settings/model', icon: <SettingOutlined />, label: <Link to="/settings/model">模型配置</Link> },
                { key: 'settings/env', icon: <SettingOutlined />, label: <Link to="/settings/env">环境变量</Link> },
                { key: 'settings/database', icon: <DatabaseOutlined />, label: <Link to="/settings/database">表数据与查询</Link> }
              ]
            }
          ]}
        />
      </Sider>
      <Layout>
        <Header className="app-header" style={{ background: '#fff', padding: 0 }}>
          <Space style={{ paddingLeft: 24 }}>
            <Typography.Title level={5} style={{ margin: 0 }}>CDSS知识生产</Typography.Title>
          </Space>
        </Header>
        <Content className="app-content" style={{ margin: '16px', background: '#f0f2f5' }}>
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  );
}
