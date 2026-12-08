import {
  AppstoreOutlined,
  BookOutlined,
  DashboardOutlined,
  HistoryOutlined,
  SettingOutlined,
  DatabaseOutlined,
  NodeIndexOutlined,
  ThunderboltOutlined,
  CloudUploadOutlined,
  ShareAltOutlined,
  SwapOutlined,
} from '@ant-design/icons';
import { Layout, Menu } from 'antd';
import { Link, Outlet, useLocation } from 'react-router-dom';
import { AiAssistant } from './AiAssistant';
const { Sider, Content } = Layout;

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
  const selectedKey = pathParts.join('/');

  // 默认展开全部分组；只想展开当前路由时改成 [baseKey]。
  const defaultOpenKeys = ['templates', 'dict', 'knowledge-data', 'settings'];

  return (
    <Layout className="app-shell">
      <Sider width={240} theme="light" className="app-sider" style={{ boxShadow: '2px 0 8px 0 rgba(29,35,41,.05)', zIndex: 10 }}>
        <div className="logo" style={{ cursor: 'pointer', background: 'transparent', color: '#0E7490', display: 'flex', alignItems: 'center', gap: 10, padding: '16px 20px' }}>
          <KnowledgeProductionIcon style={{ fontSize: 24 }} />
          <span style={{ fontSize: 18, fontWeight: 800 }}>专科知识生产</span>
        </div>
        <Menu
          theme="light"
          mode="inline"
          selectedKeys={[selectedKey]}
          defaultOpenKeys={defaultOpenKeys}
          style={{ borderRight: 0, padding: '0 8px' }}
          items={[
            { key: 'dashboard', icon: <DashboardOutlined />, label: <Link to="/dashboard">仪表盘</Link> },
            
            { key: 'documents', icon: <CloudUploadOutlined />, label: <Link to="/documents">文档管理</Link> },
            {
              key: 'templates', 
              icon: <AppstoreOutlined />, 
              label: '模板管理',
              children: [
                { key: 'templates/graph', icon: <ShareAltOutlined />, label: <Link to="/templates/graph">图谱模板</Link> },
              ]
            },
            {
              key: 'dict',
              icon: <BookOutlined />,
              label: '字典管理',
              children: [
                { key: 'dict/bindings', icon: <DatabaseOutlined />, label: <Link to="/dict/bindings">实体字典</Link> },
                { key: 'dict/synonyms', icon: <SwapOutlined />, label: <Link to="/dict/synonyms">同义词字典</Link> },
                { key: 'dict/candidates', icon: <BookOutlined />, label: <Link to="/dict/candidates">字典补充审核</Link> },
              ]
            },

            {
              key: 'knowledge-data',
              icon: <DatabaseOutlined />,
              label: '知识资产库',
              children: [
                { key: 'knowledge-data/graph', icon: <NodeIndexOutlined />, label: <Link to="/knowledge-data/graph">图谱节点实例</Link> },
                { key: 'rules', icon: <ThunderboltOutlined />, label: <Link to="/rules">规则中心</Link> },
                { key: 'rules/categories', icon: <SettingOutlined />, label: <Link to="/rules/categories">规则分类与证据来源</Link> },
              ]
            },
            { key: 'extraction-history', icon: <HistoryOutlined />, label: <Link to="/extraction-history">抽取记录</Link> },
            {
              key: 'settings', 
              icon: <SettingOutlined />, 
              label: '系统设置',
              children: [
                { key: 'settings/config', icon: <SettingOutlined />, label: <Link to="/settings/config">系统配置</Link> },
                { key: 'settings/database', icon: <DatabaseOutlined />, label: <Link to="/settings/database">表数据与查询</Link> }
              ]
            }
          ]}
        />
      </Sider>
      {/* No top header: the sidebar already carries the brand, and a 64px
          strip that only repeats it steals a full table row from data pages. */}
      <Layout>
        <Content className="app-content" style={{ background: '#f0f2f5' }}>
          <Outlet />
        </Content>
      </Layout>
      <AiAssistant />
    </Layout>
  );
}
