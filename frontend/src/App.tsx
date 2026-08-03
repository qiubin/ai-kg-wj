import { Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from './components/AppLayout';
import { Crawler } from './pages/Crawler';
import { Dashboard } from './pages/Dashboard';
import { Documents } from './pages/Documents';
import { Settings } from './pages/Settings';

import { GraphData } from './pages/knowledge/GraphData';
import { GraphTemplates } from './pages/knowledge/GraphTemplates';
import { KnowledgeData } from './pages/knowledge/KnowledgeData';
import { KnowledgeTemplates } from './pages/knowledge/KnowledgeTemplates';
import { VectorData } from './pages/knowledge/VectorData';

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<AppLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<Dashboard />} />
        
        {/* 文档与解析 */}
        <Route path="documents">
          <Route index element={<Navigate to="list" replace />} />
          <Route path="list" element={<Documents />} />
          <Route path="crawler" element={<Crawler />} />
        </Route>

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
          <Route path="vector" element={<VectorData />} />
        </Route>

        <Route path="settings" element={<Settings />} />
      </Route>
    </Routes>
  );
}
