import { Alert, Button, Modal, Progress, Segmented, Tabs, Tag } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { aiReviewNode, type NodeReviewReport, type NodeReviewSource } from '../../api/knowledge';
import './nodeAiReview.css';

export interface ReviewableNode {
  id: string;
  name?: string;
  doc_id?: string | null;
  documentName?: string;
}

export interface NodeReviewScope {
  title?: string;
  nodes: ReviewableNode[];
}

type Result = { report: NodeReviewReport } | { error: string };

const assessment = {
  needs_revision: { label: '建议修订', color: 'orange' },
  insufficient_evidence: { label: '证据不足', color: 'gold' },
  no_obvious_issue: { label: '未见明显问题', color: 'cyan' },
} as const;

function status(result?: Result, running?: boolean) {
  if (running) return { label: '审核中', color: 'processing' };
  if (!result) return { label: '待审核', color: 'default' };
  return 'error' in result ? { label: '失败', color: 'error' } : assessment[result.report.assessment];
}

function errorDetail(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  return typeof detail === 'string' ? detail : '暂时无法获取审核结果，请稍后重试。';
}

function ReviewReport({ report, onOpenSource }: {
  report: NodeReviewReport;
  onOpenSource?: (source: NodeReviewSource) => void;
}) {
  const lookup = report.lookup;
  const candidates = lookup?.candidates || [];
  const sourceCount = report.sources.length;
  const hasNotes = report.findings.length > 0 || report.missing_information.length > 0;
  return (
    <>
      <p className="node-review-summary">{report.summary}</p>
      <Tabs size="small" items={[
        {
          key: 'findings',
          label: '节点核对',
          children: (
            <div className="node-review-notes">
              <section className="node-review-note">
                <h4>已保存的原文依据（{sourceCount}）</h4>
                {!sourceCount && <p className="node-review-summary">当前节点没有可核验的已保存引句，请查看「原文回查」。</p>}
                {report.sources.map((source, index) => (
                  <div key={index}>
                    <div className="node-review-line">
                      <strong>{source.field}{source.page_no != null ? ` · 第 ${source.page_no} 页` : ''}</strong>
                      {onOpenSource && <Button size="small" type="link" onClick={() => onOpenSource(source)}>查看原文</Button>}
                    </div>
                    <blockquote>{source.quote}</blockquote>
                  </div>
                ))}
              </section>
              {report.findings.map((finding, index) => (
                <section key={index} className="node-review-note">
                  <h4>{finding.area}</h4>
                  <p>{finding.problem}</p>
                  {finding.evidence && <blockquote>{finding.evidence}</blockquote>}
                  {finding.suggestion && <p><strong>处理建议</strong>　{finding.suggestion}</p>}
                </section>
              ))}
              {report.missing_information.length > 0 && (
                <section className="node-review-note">
                  <h4>待补充信息</h4>
                  <ul>{report.missing_information.map((item, index) => <li key={index}>{item}</li>)}</ul>
                </section>
              )}
              {!hasNotes && <p className="node-review-placeholder">暂无需复核的问题</p>}
            </div>
          ),
        },
        {
          key: 'lookup',
          label: `原文回查 (${candidates.length})`,
          children: (
            <div className="node-review-notes">
              <section className="node-review-note">
                <h4>{lookup?.scope === 'disease' ? '按病种在同一份指南内查找' : '按节点名称在来源文档内查找'}</h4>
                {!!lookup?.terms.length && <p className="node-review-summary">检索词　{lookup.terms.join('、')}</p>}
                {!candidates.length && <p className="node-review-summary">未找到同时符合关键词和上下文的原文段落。</p>}
              </section>
              {candidates.map(source => (
                <section key={source.source_id} className="node-review-note">
                  <div className="node-review-line">
                    <h4>{source.matched_term}{source.page_no != null ? ` · 第 ${source.page_no} 页` : ''}</h4>
                    {onOpenSource && <Button size="small" type="link" onClick={() => onOpenSource({
                      ...source, quote: source.supporting_quote || source.quote,
                    })}>查看原文</Button>}
                  </div>
                  {source.section_title && <p className="node-review-summary">{source.section_title}</p>}
                  <blockquote>{source.supporting_quote || source.quote}</blockquote>
                  <div>
                    {source.status === 'supported' ? (
                      <>
                        <strong>AI 建议可支持　</strong>
                        {source.supported_fields.map(field => <Tag key={field} color="cyan">{field}</Tag>)}
                      </>
                    ) : <Tag color="gold">{source.status === 'insufficient' ? '尚不足以支持字段' : '候选段落 · 待人工核对'}</Tag>}
                  </div>
                  {source.note && <p>{source.note}</p>}
                </section>
              ))}
            </div>
          ),
        },
      ]} />
    </>
  );
}

function ReviewWorkspace({ scope, onOpenSource }: {
  scope: NodeReviewScope;
  onOpenSource?: (node: ReviewableNode, source: NodeReviewSource) => void;
}) {
  const { nodes } = scope;
  const batch = nodes.length > 1;
  const [selectedId, setSelectedId] = useState(nodes[0].id);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [results, setResults] = useState<Record<string, Result>>({});
  const [workingId, setWorkingId] = useState<string>();
  const [running, setRunning] = useState(false);
  const activeRun = useRef<AbortController | null>(null);
  useEffect(() => () => {
    activeRun.current?.abort();
    activeRun.current = null;
  }, []);

  const finished = nodes.filter(node => results[node.id]).length;
  const failed = nodes.filter(node => results[node.id] && 'error' in results[node.id]);
  const needsAttention = (node: ReviewableNode) => {
    const result = results[node.id];
    return result && ('error' in result || result.report.assessment !== 'no_obvious_issue');
  };
  const issues = nodes.filter(needsAttention);
  const visible = onlyIssues ? issues : nodes;
  const selected = visible.find(node => node.id === selectedId) || visible[0];
  const result = selected && results[selected.id];

  async function run(mode: 'remaining' | 'retry' | 'all') {
    if (activeRun.current) return;
    const queue = mode === 'retry' ? failed : mode === 'all' ? nodes : nodes.filter(node => !results[node.id]);
    if (!queue.length) return;
    const request = new AbortController();
    activeRun.current = request;
    setRunning(true);
    setOnlyIssues(false);
    if (mode !== 'remaining') {
      const retryIds = new Set(queue.map(node => node.id));
      setResults(previous => Object.fromEntries(Object.entries(previous).filter(([id]) => !retryIds.has(id))));
    }
    try {
      for (const node of queue) {
        if (request.signal.aborted) break;
        setWorkingId(node.id);
        let next: Result;
        try {
          next = { report: await aiReviewNode(node.id, request.signal) };
        } catch (error) {
          next = { error: errorDetail(error) };
        }
        if (request.signal.aborted) break;
        setResults(previous => ({ ...previous, [node.id]: next }));
      }
    } finally {
      if (activeRun.current === request) {
        activeRun.current = null;
        setWorkingId(undefined);
        setRunning(false);
      }
    }
  }

  let runLabel = batch ? '开始批量审核' : '开始审核';
  if (finished === nodes.length) runLabel = batch ? '重新批量审核' : '重新审核';
  else if (finished) runLabel = '继续审核';

  return (
    <div className="node-review">
      <header className="node-review-header">
        <div>
          <h3>{scope.title || nodes[0].name || '图谱节点'}</h3>
          <p>{batch ? `逐条核对 ${nodes.length} 个节点并回查原文` : '核对节点现有信息，再回查来源文档'}</p>
        </div>
        <div className="node-review-actions">
          {!!failed.length && batch && !running && (
            <Button onClick={() => void run('retry')}>重试失败项</Button>
          )}
          {running ? <Button onClick={() => activeRun.current?.abort()}>停止审核</Button> : (
            <Button type="primary" onClick={() => void run(finished === nodes.length ? 'all' : 'remaining')}>
              {runLabel}
            </Button>
          )}
        </div>
      </header>
      {batch && (
        <div className="node-review-progress" aria-live="polite">
          <span>{finished}/{nodes.length} 已处理{issues.length > 0 ? ` · ${issues.length} 条需复核` : ''}</span>
          <Progress percent={Math.round(finished * 100 / nodes.length)} size="small" showInfo={false} />
        </div>
      )}
      <div className={batch ? 'node-review-layout node-review-batch' : 'node-review-layout'}>
        {batch && (
          <aside className="node-review-queue" aria-label="审核节点">
            <Segmented size="small" block value={onlyIssues ? 'issues' : 'all'}
              options={[{ value: 'all', label: '全部节点' }, { value: 'issues', label: '需复核' }]}
              onChange={value => setOnlyIssues(value === 'issues')}
            />
            <div className="node-review-queue-items">
              {visible.map(node => {
                const itemStatus = status(results[node.id], workingId === node.id);
                return (
                  <button key={node.id} type="button" className="node-review-queue-item"
                    aria-pressed={selected?.id === node.id} onClick={() => setSelectedId(node.id)}>
                    <strong>{node.name || node.id}</strong>
                    <small>{node.documentName}</small>
                    <Tag color={itemStatus.color}>{itemStatus.label}</Tag>
                  </button>
                );
              })}
              {!visible.length && <p className="node-review-summary">暂无需复核的节点</p>}
            </div>
          </aside>
        )}
        <section className="node-review-content" aria-live={batch ? 'off' : 'polite'}>
          {selected && result && (
            <>
              <div className="node-review-line">
                {batch && <h3>{selected.name || selected.id}</h3>}
                <Tag color={status(result).color}>{status(result).label}</Tag>
              </div>
              {'error' in result ? <Alert showIcon type="error" title={result.error} /> : (
                <ReviewReport key={selected.id} report={result.report}
                  onOpenSource={onOpenSource && selected.doc_id ? source => onOpenSource(selected, source) : undefined}
                />
              )}
            </>
          )}
          {(!selected || !result) && (
            <p className="node-review-placeholder">
              {selected && workingId === selected.id ? '正在核对原文与节点信息…'
                : onlyIssues ? '待审核结果生成后可在这里查看' : '审核完成后可在这里查看建议和原文依据'}
            </p>
          )}
        </section>
      </div>
    </div>
  );
}

export function NodeAiReviewDialog({ scope, onClose, onOpenSource }: {
  scope?: NodeReviewScope;
  onClose: () => void;
  onOpenSource?: (node: ReviewableNode, source: NodeReviewSource) => void;
}) {
  const batch = (scope?.nodes.length || 0) > 1;
  return (
    <Modal
      title={batch ? '批量 AI 审核' : '节点 AI 审核'}
      open={Boolean(scope?.nodes.length)}
      onCancel={onClose}
      footer={null}
      destroyOnHidden
      maskClosable={false}
      width={batch ? 960 : 680}
      styles={{ body: { maxHeight: '72vh', overflowY: 'auto' } }}
    >
      {scope?.nodes.length ? <ReviewWorkspace scope={scope} onOpenSource={onOpenSource} /> : null}
    </Modal>
  );
}
