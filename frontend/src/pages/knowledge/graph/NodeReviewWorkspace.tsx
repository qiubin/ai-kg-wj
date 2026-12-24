import { useLayoutEffect, useRef } from 'react';
import {
  ArrowLeftOutlined,
  BookOutlined,
  CloudUploadOutlined,
  NodeIndexOutlined,
  SaveOutlined,
} from '@ant-design/icons';
import { Alert, Button, Popconfirm, Space, Spin, Tabs, Tag, Tooltip } from 'antd';
import type { FormInstance } from 'antd';
import type {
  KgNodeDetailSummary,
  KgNodeReviewIssue,
  KgNodeRelationshipItem,
} from '../../../api/knowledge';
import type { DocumentItem } from '../../../types';
import {
  CatPill,
  extractIssueTags,
  type GraphRelationDefinition,
  type MergeNodeRow,
} from './constants';
import { DiseaseRulesSection } from './DiseaseRulesSection';
import { PendingReviewSection } from './PendingReviewSection';
import { ReviewViewStateContext } from './reviewViewState';
import { NodeInfoSection } from './NodeInfoSection';
import type { NodeTableRow } from './nodeTableColumns';
import { RelatedNodesTab, type RelatedNodesAiTriggerOptions } from './RelatedNodesTab';
import { RelationsTab, type RelationsAiTriggerOptions } from './RelationsTab';

export type ReviewSectionKey = 'pending' | 'info' | 'related_nodes' | 'relations' | 'standards' | 'rules';

function tabLabel(label: string, count?: number) {
  return count === undefined ? label : `${label} (${count})`;
}

const HARD_HEADER_FLAGS = new Set([
  'basis_no_dict_code',
  'basis_endpoint_no_code',
  'dict_conflict',
  'invalid_entity_name',
  'unknown_type',
  'empty_shell',
  'orphan_alias',
  'unattached',
]);

export function NodeReviewWorkspace({
  selectedNode,
  summary,
  detailFailed,
  detailReady,
  onRetryDetail,
  activeSection,
  setActiveSection,
  refreshKey,
  onExitToList,
  onReviewNode,
  onReviewNodeIssue,
  onRulesChanged,
  onMergeNodes,
  savingNode,
  handleSave,
  onSyncNode,
  syncingNode,
  onAiVerify,
  onAiReviewRelatedNodes,
  onAiReviewSingleRelatedNode,
  onAiReviewRelations,
  onAiReviewSingleRelation,
  onResolveExamBasis,
  onEditRelation,
  onDeleteRelationship,
  onRelationshipCreated,
  drawerForm,
  nodeTypeOptions,
  docMap,
  labelToNameMap,
  propLabelMap,
  relationOptionsFor,
  openSourceView,
  onAdoptConflict,
  adoptingConflictKey,
  onAiResolveConflicts,
  resolvingConflicts,
}: {
  selectedNode: (NodeTableRow & Record<string, any>) | null;
  summary: KgNodeDetailSummary | null;
  detailFailed: boolean;
  detailReady: boolean;
  onRetryDetail: () => void;
  activeSection: ReviewSectionKey;
  setActiveSection: (section: ReviewSectionKey) => void;
  refreshKey: number;
  onExitToList: () => void;
  onReviewNode: (nodeId: string, fallbackName?: string) => void;
  onReviewNodeIssue: (issue: KgNodeReviewIssue) => void;
  onRulesChanged: () => void;
  onMergeNodes: (candidates: MergeNodeRow[]) => void;
  savingNode: boolean;
  handleSave: () => void;
  onSyncNode: (nodeId: string) => Promise<void>;
  syncingNode: boolean;
  onAiVerify: (node: NodeTableRow) => void;
  onAiReviewRelatedNodes: (node: NodeTableRow, opts: RelatedNodesAiTriggerOptions) => void;
  onAiReviewSingleRelatedNode: (node: NodeTableRow) => void;
  onAiReviewRelations: (node: NodeTableRow, opts: RelationsAiTriggerOptions) => void;
  onAiReviewSingleRelation: (node: NodeTableRow, rel: KgNodeRelationshipItem) => void;
  onResolveExamBasis: (node: NodeTableRow) => void;
  onEditRelation: (rel: KgNodeRelationshipItem) => void;
  onDeleteRelationship: (rel: KgNodeRelationshipItem) => void;
  onRelationshipCreated: () => Promise<void> | void;
  drawerForm: FormInstance;
  nodeTypeOptions: { value: string; label: string }[];
  docMap: Record<string, DocumentItem>;
  labelToNameMap: Record<string, string>;
  propLabelMap: Record<string, string>;
  relationOptionsFor: (source: string, target: string) => GraphRelationDefinition[];
  openSourceView: (docId: string, chunkIndex: number | undefined, quote: string, page?: number, section?: string) => void;
  onAdoptConflict: (propKey: string, value: string, sourceDocId: string, sourceLabel: string) => Promise<void> | void;
  adoptingConflictKey: string | null;
  onAiResolveConflicts?: () => Promise<void> | void;
  resolvingConflicts?: boolean;
}) {
  const isDisease = Boolean(summary?.is_disease ?? (String(selectedNode?.label || '').toLowerCase() === 'disease'));
  const canResolveExamBasis = Boolean(selectedNode && selectedNode.label === 'ExamBasis' && !selectedNode.dict_term_code);
  const stdCode = String(
    selectedNode?.dict_term_code
    || selectedNode?.properties?.code
    || selectedNode?.properties?.icd10
    || '',
  ).trim();
  const hardIssueTags = extractIssueTags(selectedNode?.quality_flags).filter((t) => HARD_HEADER_FLAGS.has(t.key));
  const listStates = useRef(new Map<string, unknown>());
  const scrollPositions = useRef(new Map<string, number>());
  const contentRef = useRef<HTMLDivElement>(null);
  const tabs: { key: ReviewSectionKey; label: string }[] = [
    { key: 'pending', label: tabLabel('待处理', summary?.pending_issue_count) },
    { key: 'info', label: '节点详情' },
    { key: 'related_nodes', label: tabLabel('关联节点', summary?.related_nodes_count) },
    { key: 'relations', label: tabLabel('关联关系', summary?.relations_count) },
  ];
  if (isDisease) {
    tabs.push(
      { key: 'standards', label: tabLabel('单项标准', summary?.standards_count) },
      { key: 'rules', label: tabLabel('组合规则', summary?.rules_count) },
    );
  }
  const visibleSection = tabs.find((tab) => tab.key === activeSection)?.key ?? 'pending';
  const sectionKey = `${selectedNode?.id || ''}:${visibleSection}`;

  useLayoutEffect(() => {
    const content = contentRef.current;
    if (!content || !detailReady) return;
    const restore = () => {
      const top = scrollPositions.current.get(sectionKey) || 0;
      if (top && content.scrollHeight - content.clientHeight < top && content.querySelector('.ant-spin-spinning')) return;
      content.scrollTop = top;
      observer.disconnect();
    };
    const observer = new ResizeObserver(restore);
    if (content.firstElementChild) observer.observe(content.firstElementChild);
    restore();
    const remember = () => {
      observer.disconnect();
      scrollPositions.current.set(sectionKey, content.scrollTop);
    };
    content.addEventListener('scroll', remember);
    return () => {
      observer.disconnect();
      content.removeEventListener('scroll', remember);
    };
  }, [sectionKey, detailReady]);

  return (
    <div className="tpl-main kg-review-workspace">
      {/* 顶部栏：返回/钻取路径 + 节点身份 + 主操作 */}
      <div className="tpl-main-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0, flexWrap: 'wrap' }}>
          <Button size="small" icon={<ArrowLeftOutlined />} disabled={savingNode} onClick={onExitToList}>
            返回列表
          </Button>
          <div style={{ minWidth: 0 }}>
            <div className="tpl-main-title-row">
              <NodeIndexOutlined style={{ color: '#0E7490', fontSize: 15 }} />
              <h2 className="tpl-main-title">
                {selectedNode?.name || '加载节点…'}
              </h2>
              {selectedNode?.label && <CatPill value={selectedNode.label} labelMap={labelToNameMap} />}
              {stdCode && (
                <span className="tpl-code" style={{ color: selectedNode?.dict_term_code ? '#0e7490' : '#64748b' }}>
                  {stdCode}
                </span>
              )}
              {selectedNode && detailReady && (
                <Tag color={selectedNode.status === 'pending' ? 'gold' : 'green'} bordered={false}>
                  {selectedNode.status === 'pending' ? '待确认' : '已确认'}
                </Tag>
              )}
              {selectedNode && detailReady && (
                selectedNode.is_synced ? (
                  <span className="tpl-pill tpl-pill-teal">已同步</span>
                ) : (
                  <span className="tpl-pill">待同步</span>
                )
              )}
              {hardIssueTags.slice(0, 3).map((tag) => (
                <Tooltip key={tag.key} title={tag.desc}>
                  <Tag
                    color={tag.severity === 'error' ? 'error' : 'warning'}
                    bordered={false}
                    style={{ borderRadius: 99, marginInlineEnd: 0 }}
                  >
                    {tag.label}
                  </Tag>
                </Tooltip>
              ))}
            </div>
          </div>
        </div>

        {selectedNode && detailReady && (
          <Space size={8} wrap>
            {canResolveExamBasis && (
              <Button icon={<BookOutlined />} onClick={() => onResolveExamBasis(selectedNode)}>
                补字典
              </Button>
            )}
            {visibleSection === 'info' && (
              <Button
                type="primary"
                icon={<SaveOutlined />}
                loading={savingNode}
                onClick={handleSave}
              >
                {selectedNode.status === 'pending' ? '保存并确认' : '保存'}
              </Button>
            )}
            <Popconfirm
              title={`同步「${selectedNode.name}」到 CDSS？`}
              description="将直接确认并同步该节点、关联关系，以及对应病种的依据标准与组合规则"
              okText="确认同步"
              cancelText="取消"
              onConfirm={() => onSyncNode(selectedNode.id)}
            >
              <Button
                type="default"
                icon={<CloudUploadOutlined />}
                loading={syncingNode}
              >
                同步 CDSS
              </Button>
            </Popconfirm>
          </Space>
        )}
      </div>

      <Tabs
        className="kg-review-tabs"
        activeKey={visibleSection}
        onChange={(key) => {
          if (savingNode) return;
          const tab = tabs.find((item) => item.key === key);
          if (tab) setActiveSection(tab.key);
        }}
        items={tabs}
      />
      <div className="kg-review-content" key={sectionKey} ref={contentRef}>
        {!detailReady ? (
          !detailFailed ? <div className="kg-review-loading"><Spin size="large" /></div> : (
            <Alert type="error" showIcon message="加载节点详情失败"
              action={<Button size="small" onClick={onRetryDetail}>重试</Button>} />
          )
        ) : selectedNode && (
          <div>
            <ReviewViewStateContext.Provider value={listStates.current}>
              {visibleSection === 'pending' && (
                <PendingReviewSection
                  nodeId={selectedNode.id}
                  refreshKey={refreshKey}
                  labelMap={propLabelMap}
                  onNodeIssue={onReviewNodeIssue}
                  onEditRelation={onEditRelation}
                  openSourceView={openSourceView}
                />
              )}
              {visibleSection === 'info' && (
                <NodeInfoSection
                  key={selectedNode.id}
                  selectedNode={selectedNode}
                  drawerForm={drawerForm}
                  nodeTypeOptions={nodeTypeOptions}
                  docMap={docMap}
                  propLabelMap={propLabelMap}
                  openSourceView={openSourceView}
                  onAiVerifyProperties={() => onAiVerify(selectedNode)}
                  onAdoptConflict={onAdoptConflict}
                  adoptingConflictKey={adoptingConflictKey}
                  onAiResolveConflicts={onAiResolveConflicts}
                  resolvingConflicts={resolvingConflicts}
                />
              )}

              {visibleSection === 'related_nodes' && (
                <RelatedNodesTab
                  nodeId={selectedNode.id}
                  selectedNodeName={selectedNode.name || ''}
                  refreshKey={refreshKey}
                  docMap={docMap}
                  labelToNameMap={labelToNameMap}
                  openSourceView={openSourceView}
                  onReviewNode={onReviewNode}
                  onMergeNodes={onMergeNodes}
                  onResolveExamBasis={onResolveExamBasis}
                  onAiReviewRelatedNodes={(opts) => onAiReviewRelatedNodes(selectedNode, opts)}
                  onAiReviewSingleNode={onAiReviewSingleRelatedNode}
                />
              )}

              {visibleSection === 'relations' && (
                <RelationsTab
                  selectedNode={selectedNode}
                  refreshKey={refreshKey}
                  labelToNameMap={labelToNameMap}
                  relationOptionsFor={relationOptionsFor}
                  openSourceView={openSourceView}
                  onReviewNode={onReviewNode}
                  onEditRelation={onEditRelation}
                  onDeleteRelationship={onDeleteRelationship}
                  onRelationshipCreated={onRelationshipCreated}
                  onAiReviewRelations={(opts) => onAiReviewRelations(selectedNode, opts)}
                  onAiReviewSingleRelation={(rel) => onAiReviewSingleRelation(selectedNode, rel)}
                />
              )}

              {(visibleSection === 'standards' || visibleSection === 'rules') && (
                <DiseaseRulesSection
                  key={summary?.disease_code}
                  section={visibleSection}
                  diseaseCode={summary?.disease_code || ''}
                  refreshKey={refreshKey}
                  onChanged={onRulesChanged}
                  docMap={docMap}
                />
              )}
            </ReviewViewStateContext.Provider>
          </div>
        )}
      </div>
    </div>
  );
}
