import React, { useState, useEffect } from 'react'
import TagRules from './pages/TagRules'
import TagDictMgr from './pages/TagDictMgr'
import ClinicalRules from './pages/ClinicalRules'
import axios from 'axios'
import RuleEditor from './pages/RuleEditor'
import RulePageEditor from './pages/RulePageEditor'
import RuleTypeMgr from './pages/RuleTypeMgr'
import DataElementMgr from './pages/DataElementMgr'
import DictionaryMgr from './pages/DictionaryMgr'
import ConditionModelMgr from './pages/ConditionModelMgr'
import ResultModelMgr from './pages/ResultModelMgr'
import RuleExecute from './pages/RuleExecute'
import SystemMenu from './pages/SystemMenu'
import PipelineDesigner from './pages/PipelineDesigner'
import PipelineList from './pages/PipelineList'
import ClinicalPathwayMgr from './pages/ClinicalPathwayMgr'
import DecisionTest from './pages/DecisionTest'
import ScenarioTest from './pages/ScenarioTest'

const NAV_ITEMS = [
  { key: 'clinical', label: 'HCM 黄金规则' },
  { key: 'tagConfig', label: '接口规则配置' },
  { key: 'tagTest', label: '接口执行测试' },
  { key: 'tagDicts', label: '动作与条件字典' },
  { key: 'types', label: '规则类型' },
  { key: 'execute', label: '规则执行' },
  { key: 'scenario', label: '场景测试' },
  { key: 'pipeline', label: '流程编排' },
  { key: 'pathway', label: '临床大路径' },
  { key: 'decision', label: '决策测试台' },
  { key: 'system', label: '系统管理' },
]

const PAGE_NAME_MAP = {
  'types': '规则类型',
  'execute': '规则执行',
  'scenario': '场景测试',
  'pipeline': '流程编排',
  'pathway': '临床大路径',
  'decision': '决策测试台',
  'system': '系统管理',
  'editor': '规则编辑器',
}

function recordAccess(pageName) {
  if (!pageName) return
  axios.post('/api/v1/access-logs', { pageName }).catch(() => {})
}

function App() {
  const [currentPage, setCurrentPage] = useState(() => new URLSearchParams(location.search).get('page') || 'types')

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const page = params.get('page')
    if (page) {
      const pageMap = {
        'editor': 'editor',
        'pageEditor': 'pageEditor',
        'types': 'types',
        'system': 'system',
        'execute': 'execute',
        'scenario': 'scenario',
        'pipeline': 'pipeline',
        'pipelineEditor': 'pipelineEditor',
        'pathway': 'pathway',
        'decision': 'decision',
      }
      if (pageMap[page]) {
        setCurrentPage(pageMap[page])
        recordAccess(PAGE_NAME_MAP[pageMap[page]])
      }
    }
  }, [])

  const handleNavClick = (key, saved = false) => {
    if (currentPage === 'tagConfig' && key !== 'tagConfig' && !saved &&
        !window.dispatchEvent(new Event('sdms-leave', { cancelable: true }))) return
    setCurrentPage(key)
    window.history.replaceState({}, '', '/?page=' + key)
    recordAccess(PAGE_NAME_MAP[key])
  }

  const renderPage = () => {
    switch (currentPage) {
      case 'tagConfig': case 'tagTest': return <TagRules testing={currentPage === 'tagTest'} navigate={handleNavClick} />
      case 'tagDicts': return <TagDictMgr />
      case 'clinical': return <ClinicalRules />
      case 'editor': return <RuleEditor />
      case 'pageEditor': return <RulePageEditor />
      case 'types': return <RuleTypeMgr />
      case 'dataElements': return <DataElementMgr />
      case 'dictionaries': return <DictionaryMgr />
      case 'models': return <ConditionModelMgr />
      case 'results': return <ResultModelMgr />
      case 'execute': return <RuleExecute />
      case 'scenario': return <ScenarioTest />
      case 'pipeline': return <PipelineList />
      case 'pipelineEditor': return <PipelineDesigner />
      case 'pathway': return <ClinicalPathwayMgr />
      case 'decision': return <DecisionTest />
      case 'system': return <SystemMenu />
      default: return <RuleTypeMgr />
    }
  }

  return (
    <div style={{ height: '100vh', display: 'flex', flexDirection: 'column' }}>
      <div style={{ display: 'flex', alignItems: 'center', background: '#001529', padding: '0 24px', height: 64 }}>
        <div style={{ color: '#fff', fontSize: 18, fontWeight: 'bold', marginRight: 40, whiteSpace: 'nowrap' }}>规则引擎</div>
        <div style={{ display: 'flex', flex: 1, gap: 4, overflowX: 'auto' }}>
          {NAV_ITEMS.map(item => (
            <div
              key={item.key}
              onClick={() => handleNavClick(item.key)}
              style={{
                whiteSpace: 'nowrap', padding: '0 10px', height: 64, lineHeight: '64px',
                color: currentPage === item.key ? '#fff' : 'rgba(255,255,255,0.65)',
                background: currentPage === item.key ? '#1890ff' : 'transparent',
                cursor: 'pointer', fontSize: 14, transition: 'all 0.3s',
              }}
            >
              {item.label}
            </div>
          ))}
        </div>
      </div>
      <div style={{ flex: 1, overflow: 'auto' }}>
        {renderPage()}
      </div>
    </div>
  )
}

export default App
