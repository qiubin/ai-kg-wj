import { Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from './components/AppLayout';
import { Dashboard } from './pages/Dashboard';
import { DatabaseExplorer } from './pages/DatabaseExplorer';
import { Documents } from './pages/Documents';

import { GraphData } from './pages/knowledge/GraphData';
import { GraphTemplates } from './pages/knowledge/GraphTemplates';
import { KnowledgeData } from './pages/knowledge/KnowledgeData';
import { KnowledgeTemplates } from './pages/knowledge/KnowledgeTemplates';

import { EnvSettings } from './pages/settings/EnvSettings';
import { ModelSettings } from './pages/settings/ModelSettings';

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<AppLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<Dashboard />} />
        
        {/* 文档与解析 */}
        <Route path="documents" element={<Documents />} />

        {/* 模板管理 */}
        <Route path="templates">
          <Route index element={<Navigate to="knowledge" replace />} />
          <Route path="knowledge" element={<KnowledgeTemplates />} />
          <Route path="graph" element={<GraphTemplates />} />
        </Route>

        {/* 知识数据 */}
        <Route path="knowledge-data">
          <Route index element={<Navigate to="graph" replace />} />
          <Route path="graph" element={<GraphData />} />
          <Route path="structured" element={<KnowledgeData />} />
        </Route>

        {/* 系统设置 */}
        <Route path="settings">
          <Route index element={<Navigate to="model" replace />} />
          <Route path="model" element={<ModelSettings />} />
          <Route path="env" element={<EnvSettings />} />
          <Route path="database" element={<DatabaseExplorer />} />
        </Route>
      </Route>
    </Routes>
  );
}

