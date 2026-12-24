import {
  AppstoreOutlined, DashboardOutlined, HistoryOutlined, SettingOutlined,
  DatabaseOutlined, NodeIndexOutlined, ThunderboltOutlined, CloudUploadOutlined,
  ShareAltOutlined, SwapOutlined, MenuFoldOutlined, MenuUnfoldOutlined, AuditOutlined,
  ExperimentOutlined, TableOutlined, ReadOutlined, BookOutlined,
} from '@ant-design/icons';
import { Button, Layout, Menu, type MenuProps } from 'antd';
import { useEffect, useState } from 'react';
import { Link, Outlet, useLocation } from 'react-router-dom';
import { AiAssistant } from './AiAssistant';

function entry(path: string, name: string, Icon: typeof DashboardOutlined) {
  return { key: path, icon: <Icon />, label: <Link to={path}>{name}</Link> };
}

const menuItems = [
  entry('/dashboard', '仪表盘', DashboardOutlined),
  entry('/hcm-lab', 'HCM 专病预研', ExperimentOutlined),
  entry('/documents', '文档管理', CloudUploadOutlined),
  {
    key: 'templates', label: '模板管理', icon: <AppstoreOutlined />,
    children: [
      entry('/templates/graph', '图谱模板', ShareAltOutlined),
      entry('/rules/categories', '规则配置', SettingOutlined),
    ],
  },
  {
    key: 'dict', label: '字典管理', icon: <BookOutlined />,
    children: [
      entry('/dict/bindings', '实体字典', DatabaseOutlined),
      entry('/dict/synonyms', '同义词字典', SwapOutlined),
      entry('/dict/candidates', '字典补充审核', AuditOutlined),
    ],
  },
  {
    key: 'knowledge-data', label: '知识资产库', icon: <DatabaseOutlined />,
    children: [
      entry('/knowledge-data/graph', '知识图谱', NodeIndexOutlined),
      entry('/rules', '规则中心', ThunderboltOutlined),
    ],
  },
  entry('/extraction-history', '抽取记录', HistoryOutlined),
  {
    key: 'settings', label: '系统设置', icon: <SettingOutlined />,
    children: [
      entry('/settings/config', '系统配置', SettingOutlined),
      entry('/settings/database', '表数据与查询', TableOutlined),
    ],
  },
] satisfies MenuProps['items'];

const groups = menuItems.filter(item => 'children' in item);

export function AppLayout() {
  const { pathname } = useLocation();
  const [openKeys, setOpenKeys] = useState(() => groups.map(group => group.key));
  useEffect(() => {
    const parent = groups.find(group => group.children.some(child => child.key === pathname));
    if (parent) setOpenKeys(keys => keys.includes(parent.key) ? keys : [...keys, parent.key]);
  }, [pathname]);

  const [compact, setCompact] = useState(() => window.innerWidth < 1160);
  useEffect(() => {
    const media = window.matchMedia('(max-width: 1159px)');
    const update = () => setCompact(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  const toggleLabel = compact ? '展开导航' : '收起导航';

  return (
    <Layout className="app-shell">
      <Layout.Sider width={216} collapsedWidth={64} collapsed={compact} theme="light" className="app-sider">
        <Link to="/dashboard" className="brand" aria-label="专科知识生产首页">
          <ReadOutlined />
          {!compact && '专科知识生产'}
        </Link>
        <nav className="workspace-nav" aria-label="主导航">
          <Menu
            key={compact ? 'icons' : 'tree'}
            mode="inline"
            inlineIndent={14}
            items={menuItems}
            selectedKeys={[pathname]}
            openKeys={compact ? undefined : openKeys}
            onOpenChange={compact ? undefined : setOpenKeys}
          />
        </nav>
        <div className="nav-footer">
          <AiAssistant compact={compact} />
          <Button type="text" title={toggleLabel} aria-label={toggleLabel} onClick={() => setCompact(!compact)}
            icon={compact ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />} />
        </div>
      </Layout.Sider>
      <Layout>
        <Layout.Content className="app-content">
          <Outlet />
        </Layout.Content>
      </Layout>
    </Layout>
  );
}
