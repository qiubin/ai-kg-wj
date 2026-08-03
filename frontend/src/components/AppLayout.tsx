import { 
  AppstoreOutlined, 
  BookOutlined, 
  DashboardOutlined, 
  FileTextOutlined, 
  GlobalOutlined,
  SettingOutlined, 
  BuildOutlined, 
  ProfileOutlined, 
  DatabaseOutlined, 
  NodeIndexOutlined, 
  CloudUploadOutlined,
  ShareAltOutlined
} from '@ant-design/icons';
import { Layout, Menu, Typography, Space } from 'antd';
import { Link, Outlet, useLocation } from 'react-router-dom';

const { Header, Sider, Content } = Layout;

export function AppLayout() {
  const location = useLocation();
  const pathParts = location.pathname.split('/').filter(Boolean);
  
  const baseKey = pathParts[0] || 'dashboard';
  const selectedKey = pathParts.join('/');
  
  const openKeys = [baseKey];

  return (
    <Layout className="app-shell" style={{ minHeight: '100vh' }}>
      <Sider width={240} theme="light" className="app-sider" style={{ boxShadow: '2px 0 8px 0 rgba(29,35,41,.05)', zIndex: 10 }}>
        <div className="logo" style={{ cursor: 'pointer', background: 'transparent', color: '#0E7490' }}>
          <BookOutlined style={{ fontSize: 24 }} />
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
            
            { 
              key: 'documents', 
              icon: <CloudUploadOutlined />, 
              label: '文档与解析',
              children: [
                { key: 'documents/list', icon: <FileTextOutlined />, label: <Link to="/documents/list">源文档管理</Link> },
                { key: 'documents/crawler', icon: <GlobalOutlined />, label: <Link to="/documents/crawler">网站爬取</Link> }
              ]
            },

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
                { key: 'knowledge-data/structured', icon: <DatabaseOutlined />, label: <Link to="/knowledge-data/structured">结构化档案库</Link> },
                { key: 'knowledge-data/vector', icon: <AppstoreOutlined />, label: <Link to="/knowledge-data/vector">向量索引库</Link> }
              ]
            },

            { key: 'settings', icon: <SettingOutlined />, label: <Link to="/settings">系统设置</Link> }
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
