import { ResearchSwitch } from './pages/hcm/ResearchSwitch';
import { Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from './components/AppLayout';
import { Dashboard } from './pages/Dashboard';
import { DatabaseExplorer } from './pages/DatabaseExplorer';
import { Documents } from './pages/Documents';
import { ExtractionHistory } from './pages/ExtractionHistory';

import { GraphData } from './pages/knowledge/GraphData';
import { GraphTemplates } from './pages/knowledge/GraphTemplates';
import { DictBindings } from './pages/knowledge/DictBindings';
import { DictCandidateReview } from './pages/knowledge/DictCandidateReview';
import { DictSynonyms } from './pages/knowledge/DictSynonyms';
import RuleWorkbench from './pages/knowledge/RuleWorkbench';
import RuleCategoryConfigPage from './pages/knowledge/ruleCategories/RuleCategoryConfigPage';

import { SystemSettings } from './pages/settings/SystemSettings';

import {lazy, Suspense} from 'react';
const Profiles=lazy(()=>import('./pages/hcm/Profiles'));
const GoldenRules=lazy(()=>import('./pages/hcm/GoldenRules'));
const Mapping = lazy(() => import('./pages/hcm/Mapping'));
const HcmLab = lazy(() => import('./pages/hcm/Lab'));

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<AppLayout />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="hcm-lab" element={<Suspense fallback="预研工作台加载中…"><HcmLab /></Suspense>} />
        <Route path="dashboard" element={<Dashboard />} />
        
        {/* 文档与解析 */}
        <Route path="documents" element={<Documents />} />
        <Route path="extraction-history" element={<ExtractionHistory />} />

        {/* 模板管理：静态知识模板已隐藏，仅保留图谱模板 */}
        <Route path="templates">
          <Route index element={<Navigate to="graph" replace />} />
          <Route path="knowledge" element={<Navigate to="/templates/graph" replace />} />
          <Route path="graph" element={<GraphTemplates />} />
          <Route path="graph/hcm" element={<Suspense fallback="加载专病模板…"><Mapping /></Suspense>} />
          {/* 旧路由兼容重定向到字典管理 */}
          <Route path="dict-bindings" element={<Navigate to="/dict/bindings" replace />} />
          <Route path="synonyms" element={<Navigate to="/dict/synonyms" replace />} />
        </Route>

        {/* 字典管理：字典绑定与独立本地同义词管理 */}
        <Route path="dict">
          <Route index element={<Navigate to="bindings" replace />} />
          <Route path="bindings" element={<DictBindings />} />
          <Route path="synonyms" element={<DictSynonyms />} />
          <Route path="candidates" element={<DictCandidateReview />} />
        </Route>

        {/* 图谱数据：结构化知识已隐藏 */}
        <Route path="knowledge-data">
          <Route index element={<Navigate to="graph" replace />} />
          <Route path="structured" element={<Navigate to="/knowledge-data/graph" replace />} />
          <Route path="graph" element={<ResearchSwitch mode="graph"><GraphData /></ResearchSwitch>} />
        </Route>

        {/* 规则中心：单指标依据标准 + 多指标组合规则统一图形工作台 */}
        <Route path="rules">
          <Route index element={<ResearchSwitch mode="rules"><RuleWorkbench /></ResearchSwitch>} />
          <Route path="hcm-golden" element={<Suspense fallback="加载 HCM 黄金规则…"><GoldenRules/></Suspense>} />
          <Route path="hcm-templates" element={<Suspense fallback="加载规则模板…"><Profiles/></Suspense>} />
          <Route path="categories" element={<RuleCategoryConfigPage />} />
          <Route path="drafts" element={<Navigate to="/rules" replace />} />
          <Route path="standards" element={<Navigate to="/rules" replace />} />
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

