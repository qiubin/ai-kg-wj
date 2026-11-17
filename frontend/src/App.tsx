import { Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from './components/AppLayout';
import { Dashboard } from './pages/Dashboard';
import { DatabaseExplorer } from './pages/DatabaseExplorer';
import { Documents } from './pages/Documents';

import { GraphData } from './pages/knowledge/GraphData';
import { GraphTemplates } from './pages/knowledge/GraphTemplates';
import GeneratedRules from './pages/knowledge/GeneratedRules';
import BasisStandards from './pages/knowledge/BasisStandards';

import { SystemSettings } from './pages/settings/SystemSettings';

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<AppLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<Dashboard />} />
        
        {/* 文档与解析 */}
        <Route path="documents" element={<Documents />} />

        {/* 模板管理：静态知识模板已隐藏，仅保留图谱模板 */}
        <Route path="templates">
          <Route index element={<Navigate to="graph" replace />} />
          <Route path="knowledge" element={<Navigate to="/templates/graph" replace />} />
          <Route path="graph" element={<GraphTemplates />} />
        </Route>

        {/* 图谱数据：结构化知识已隐藏 */}
        <Route path="knowledge-data">
          <Route index element={<Navigate to="graph" replace />} />
          <Route path="structured" element={<Navigate to="/knowledge-data/graph" replace />} />
          <Route path="graph" element={<GraphData />} />
        </Route>

        {/* 规则中心：依据边 → LLM 起草 → 人审 → 执行 */}
        <Route path="rules">
          <Route index element={<Navigate to="drafts" replace />} />
          <Route path="drafts" element={<GeneratedRules />} />
          <Route path="standards" element={<BasisStandards />} />
        </Route>

        {/* 系统设置 */}
        <Route path="settings">
          <Route index element={<Navigate to="config" replace />} />
          <Route path="config" element={<SystemSettings />} />
          <Route path="database" element={<DatabaseExplorer />} />
          {/* 旧路由兼容重定向 */}
          <Route path="model" element={<Navigate to="/settings/config?tab=model" replace />} />
          <Route path="database-config" element={<Navigate to="/settings/config?tab=database" replace />} />
          <Route path="env" element={<Navigate to="/settings/config?tab=env" replace />} />
        </Route>
      </Route>
    </Routes>
  );
}

