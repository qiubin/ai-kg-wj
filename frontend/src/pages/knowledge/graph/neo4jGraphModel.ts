import type cytoscape from 'cytoscape';
import type { ElementDefinition } from 'cytoscape';
import type { LayoutEdgeInput, LayoutNodeInput } from './neo4jLayout';
import {
  countExpandableChildren,
  findPathFromRoots,
  formatJudgmentSummary,
  getNodeVisual,
  LABEL_CLINICAL_ORDER,
  type SubgraphIndex,
} from './panoramaTypes';

/** 疏朗首屏默认精选节点上限（类似 Neo4j Browser 官方默认 LIMIT 25，保证充裕留白） */
export const CURATED_NODE_LIMIT = 24;
/** 只有 1-hop 节点总数超过此阈值时才启用静默精选默认视图，小病种直接全显 */
export const CURATED_TRIGGER_THRESHOLD = 28;

export type GraphScopeMode = 'curated' | 'all' | `label:${string}`;

export interface LabelPillItem {
  label: string;
  shortName: string;
  color: string;
  count: number;
}

export interface GraphBuildOutput {
  elements: ElementDefinition[];
  layoutNodes: LayoutNodeInput[];
  layoutEdges: LayoutEdgeInput[];
  visibleRealCount: number;
  visibleEdgeCount: number;
  totalHop1Count: number;
  curatedCount: number;
}

function truncateLabel(text: string, maxLen: number): string {
  const s = (text || '').trim();
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

function charVisualUnits(ch: string): number {
  return ch.charCodeAt(0) > 255 ? 1 : 0.56;
}

function strVisualUnits(s: string): number {
  let u = 0;
  for (const ch of s) u += charVisualUnits(ch);
  return u;
}

/**
 * 按中英文视觉宽度精确折行，并优先在空格或连字符处断行（避免把 `HCM Risk-SCD` 断成 `HCM Ris / k-SCD`），
 * 确保文字稳稳落在 Neo4j 圆球内部、绝不碰边溢出。
 */
export function wrapCircleText(raw: string, maxUnitsPerLine: number, maxLines: number): string {
  const s = (raw || '').trim();
  if (!s) return '';

  // 将文本切分为自然词元（中文逐字、英文单词/连字符块为整词、空白折叠）
  const tokens: string[] = [];
  let buf = '';
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (/\s/.test(ch)) {
      if (buf) {
        tokens.push(buf);
        buf = '';
      }
      if (tokens.length > 0 && tokens[tokens.length - 1] !== ' ') {
        tokens.push(' ');
      }
    } else if (ch.charCodeAt(0) > 255) {
      if (buf) {
        tokens.push(buf);
        buf = '';
      }
      tokens.push(ch);
    } else if (ch === '-' || ch === '/' || ch === '·') {
      if (buf) {
        tokens.push(buf);
        buf = '';
      }
      tokens.push(ch);
    } else {
      buf += ch;
    }
  }
  if (buf) tokens.push(buf);

  const lines: string[] = [];
  let cur = '';
  let units = 0;

  const pushTruncatedFinal = (line: string): string => {
    let trimmed = line.trimEnd();
    while (trimmed.length > 1 && strVisualUnits(trimmed) + 0.8 > maxUnitsPerLine) {
      trimmed = trimmed.slice(0, -1);
    }
    lines.push(`${trimmed}…`);
    return lines.join('\n');
  };

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (tok === ' ' && cur.length === 0) continue;

    const tokUnits = strVisualUnits(tok);

    // 单个超长英文词（超过整行宽）按字符安全拆开
    if (tokUnits > maxUnitsPerLine && cur.length === 0) {
      let piece = '';
      let pUnits = 0;
      for (let j = 0; j < tok.length; j += 1) {
        const ch = tok[j];
        const cw = charVisualUnits(ch);
        if (pUnits + cw > maxUnitsPerLine && piece.length > 0) {
          if (lines.length === maxLines - 1) {
            return pushTruncatedFinal(piece);
          }
          lines.push(piece);
          piece = ch;
          pUnits = cw;
        } else {
          piece += ch;
          pUnits += cw;
        }
      }
      cur = piece;
      units = pUnits;
      continue;
    }

    if (units + tokUnits > maxUnitsPerLine && cur.length > 0) {
      if (lines.length === maxLines - 1) {
        // 如果最后一个词元本身还能塞下前几个字母，再加省略号更直观
        const remaining = tok === ' ' ? '' : tok;
        let combined = cur.trimEnd();
        for (const ch of remaining) {
          const cw = charVisualUnits(ch);
          if (strVisualUnits(combined) + cw + 0.8 > maxUnitsPerLine) break;
          combined += ch;
        }
        return pushTruncatedFinal(combined);
      }
      lines.push(cur.trimEnd());
      if (tok === ' ') {
        cur = '';
        units = 0;
      } else if (tokUnits > maxUnitsPerLine) {
        // 放不下的长词交给下一轮拆字
        cur = '';
        units = 0;
        i -= 1;
      } else {
        cur = tok;
        units = tokUnits;
      }
    } else {
      cur += tok;
      units += tokUnits;
    }
  }

  if (cur.trim()) lines.push(cur.trim());
  return lines.join('\n');
}

/** 格式化圆球内部文字：干净居中自动折行、不碰圆形边界，带下级时末行清晰展示 +N / − */
export function formatCircleLabel(name: string, isRoot: boolean, childCount: number, isExpanded: boolean): string {
  if (isRoot) {
    return wrapCircleText(name, 5.5, 3);
  }
  if (childCount > 0) {
    const body = wrapCircleText(name, 4.6, 2);
    return `${body}\n${isExpanded ? '−' : `+${childCount}`}`;
  }
  return wrapCircleText(name, 4.2, 2);
}

function estimateLeafPillWidth(text: string): number {
  let units = 0;
  for (const ch of text) {
    units += ch.charCodeAt(0) > 255 ? 11.4 : 6.8;
  }
  return Math.max(108, Math.min(204, Math.ceil(units) + 24));
}

/** 汇总顶部 Neo4j 完整类别胶囊数据（按临床优先级排序） */
export function buildLabelPills(index: SubgraphIndex, onlyPending: boolean): {
  totalNonRoot: number;
  items: LabelPillItem[];
} {
  const counts = new Map<string, number>();
  let totalNonRoot = 0;
  for (const n of index.nodeById.values()) {
    if (index.rootSet.has(n.id)) continue;
    if (onlyPending && !n.has_hard_issue) continue;
    totalNonRoot += 1;
    counts.set(n.label, (counts.get(n.label) || 0) + 1);
  }
  const items = [...counts.entries()]
    .sort(([la, ca], [lb, cb]) => {
      const oa = LABEL_CLINICAL_ORDER[la] ?? 99;
      const ob = LABEL_CLINICAL_ORDER[lb] ?? 99;
      if (oa !== ob) return oa - ob;
      return cb - ca;
    })
    .map(([lbl, count]) => ({
      label: lbl,
      shortName: getNodeVisual(lbl).shortName,
      color: getNodeVisual(lbl).color,
      count,
    }));
  return { totalNonRoot, items };
}

/**
 * 为大病种精选 ~24 个最具临床代表性的 1-hop 核心节点（静默默认首屏）：
 * 1) 优先纳入治疗方案等带下级节点的枢纽；
 * 2) 再按临床类别轮询选取各维度代表节点（优先挑待审项）。
 */
export function pickCuratedHop1Nodes(
  index: SubgraphIndex,
  hop1Pairs: { nodeId: string; rootId: string }[],
  limit = CURATED_NODE_LIMIT,
): { nodeId: string; rootId: string }[] {
  if (hop1Pairs.length <= CURATED_TRIGGER_THRESHOLD) return hop1Pairs;

  const pairById = new Map(hop1Pairs.map((p) => [p.nodeId, p]));
  const picked: string[] = [];
  const pickedSet = new Set<string>();

  const add = (id: string) => {
    if (pickedSet.has(id) || !pairById.has(id) || picked.length >= limit) return;
    pickedSet.add(id);
    picked.push(id);
  };

  const byLabel = new Map<string, string[]>();
  for (const { nodeId } of hop1Pairs) {
    const n = index.nodeById.get(nodeId);
    if (!n) continue;
    const arr = byLabel.get(n.label) || [];
    arr.push(nodeId);
    byLabel.set(n.label, arr);
  }

  const orderedLabels = [...byLabel.keys()].sort((la, lb) => {
    const oa = LABEL_CLINICAL_ORDER[la] ?? 99;
    const ob = LABEL_CLINICAL_ORDER[lb] ?? 99;
    if (oa !== ob) return oa - ob;
    return (byLabel.get(lb)?.length || 0) - (byLabel.get(la)?.length || 0);
  });

  for (const lbl of orderedLabels) {
    const arr = byLabel.get(lbl)!;
    arr.sort((a, b) => {
      const ca = countExpandableChildren(index, a);
      const cb = countExpandableChildren(index, b);
      if (ca !== cb) return cb - ca;
      const na = index.nodeById.get(a);
      const nb = index.nodeById.get(b);
      if ((na?.has_hard_issue ? 0 : 1) !== (nb?.has_hard_issue ? 0 : 1)) {
        return na?.has_hard_issue ? -1 : 1;
      }
      return (na?.name || '').localeCompare(nb?.name || '', 'zh-CN');
    });
  }

  for (const planLbl of ['TREATMENT_PALN', 'TreatmentPlan']) {
    for (const nid of byLabel.get(planLbl) || []) add(nid);
  }

  const hubs = hop1Pairs
    .map((p) => p.nodeId)
    .filter((id) => !pickedSet.has(id) && countExpandableChildren(index, id) > 0)
    .sort((a, b) => countExpandableChildren(index, b) - countExpandableChildren(index, a));
  for (const hid of hubs) {
    if (picked.length >= 10) break;
    add(hid);
  }

  let cursor = 0;
  let safety = 0;
  while (picked.length < limit && safety < limit * 4) {
    safety += 1;
    let addedInRound = false;
    for (const lbl of orderedLabels) {
      if (picked.length >= limit) break;
      const arr = byLabel.get(lbl)!;
      if (cursor < arr.length) {
        const candidate = arr[cursor];
        if (!pickedSet.has(candidate)) {
          add(candidate);
          addedInRound = true;
        }
      }
    }
    cursor += 1;
    if (!addedInRound && cursor > 10) break;
  }

  return picked.map((id) => pairById.get(id)!);
}

/** 构建纯粹的 Neo4j 真实节点图谱元素与布局输入 */
export function buildPureNeo4jGraph(
  index: SubgraphIndex,
  expandedNodes: Set<string>,
  expandedExternalNodes: Set<string>,
  forcedVisibleNodes: Set<string>,
  scopeMode: GraphScopeMode,
  onlyPending: boolean,
): GraphBuildOutput {
  const elements: ElementDefinition[] = [];
  const layoutNodes: LayoutNodeInput[] = [];
  const layoutEdges: LayoutEdgeInput[] = [];

  const addedNodes = new Set<string>();
  const addedEdges = new Set<string>();
  const parentOf = new Map<string, string>();
  let visibleRealCount = 0;

  const pendingCache = new Map<string, boolean>();
  const hasPendingInSubtree = (nid: string, visiting = new Set<string>()): boolean => {
    if (pendingCache.has(nid)) return pendingCache.get(nid)!;
    if (visiting.has(nid)) return false;
    visiting.add(nid);
    const node = index.nodeById.get(nid);
    let ok = Boolean(node?.has_hard_issue);
    if (!ok) {
      for (const st of index.standardsByNodeId.get(nid) || []) {
        if (st.status === 'pending' || st.status === 'stale') {
          ok = true;
          break;
        }
      }
    }
    if (!ok) {
      for (const rl of index.rulesByNodeId.get(nid) || []) {
        if (rl.status === 'pending' || rl.status === 'stale') {
          ok = true;
          break;
        }
      }
    }
    if (!ok) {
      for (const e of index.outEdgesByNode.get(nid) || []) {
        if (e.has_issue || (!index.rootSet.has(e.target) && hasPendingInSubtree(e.target, visiting))) {
          ok = true;
          break;
        }
      }
    }
    if (!ok) {
      for (const e of index.inEdgesByNode.get(nid) || []) {
        if (index.rootSet.has(e.source) && e.has_issue) {
          ok = true;
          break;
        }
      }
    }
    pendingCache.set(nid, ok);
    return ok;
  };

  const pushRealNode = (nid: string, parentId?: string) => {
    if (addedNodes.has(nid)) return;
    const node = index.nodeById.get(nid);
    if (!node) return;
    addedNodes.add(nid);
    visibleRealCount += 1;
    if (parentId && !parentOf.has(nid)) parentOf.set(nid, parentId);

    const visual = getNodeVisual(node.label);
    const isRoot = index.rootSet.has(nid);
    const childCount = countExpandableChildren(index, nid);
    const isExpanded = expandedNodes.has(nid);

    const isError =
      node.hard_issue_flags.includes('basis_no_dict_code') ||
      node.hard_issue_flags.includes('dict_conflict') ||
      node.hard_issue_flags.includes('invalid_entity_name');
    const isWarn = !isError && node.has_hard_issue;

    const nodeSize = isRoot ? 94 : childCount > 0 ? 70 : node.depth >= 2 ? 56 : 62;
    const textMaxW = isRoot ? '80px' : childCount > 0 ? '56px' : node.depth >= 2 ? '46px' : '50px';
    const labelText = formatCircleLabel(node.name, isRoot, childCount, isExpanded);

    const classes = ['real-node'];
    if (isRoot) classes.push('root-node');
    if (!isRoot && childCount > 0 && !isExpanded) classes.push('has-children');
    if (!isRoot && childCount > 0 && isExpanded) classes.push('is-expanded');
    if (node.depth >= 2) classes.push('deep-node');
    if (isError) classes.push('node-error');
    else if (isWarn) classes.push('node-warn');

    elements.push({
      data: {
        id: nid,
        label: labelText,
        fullName: node.name,
        nodeType: node.label,
        shortType: visual.shortName,
        bgColor: visual.color,
        borderColor: visual.border,
        textColor: visual.textColor,
        nodeSize,
        textMaxW,
        depth: node.depth,
        childCount,
        isRoot,
      },
      classes: classes.join(' '),
    });

    layoutNodes.push({
      id: nid,
      radius: nodeSize / 2,
      depth: isRoot ? 0 : node.depth,
      group: visual.group,
      isRoot,
      childCount,
      hasIssue: isError || isWarn,
      parentId: isRoot ? undefined : parentId,
    });
  };

  const expandChildrenOf = (parentId: string, visited = new Set<string>()) => {
    if (!expandedNodes.has(parentId) || visited.has(parentId)) return;
    visited.add(parentId);

    const outEdges = (index.outEdgesByNode.get(parentId) || []).filter(
      (e) => e.target !== parentId && !index.rootSet.has(e.target),
    );
    for (const e of outEdges) {
      if (onlyPending && !e.has_issue && !hasPendingInSubtree(e.target)) continue;
      pushRealNode(e.target, parentId);
      expandChildrenOf(e.target, new Set(visited));
    }

    if (expandedExternalNodes.has(parentId)) {
      const inEdges = (index.inEdgesByNode.get(parentId) || []).filter(
        (e) => e.source !== parentId && !index.rootSet.has(e.source),
      );
      for (const e of inEdges) {
        pushRealNode(e.source, parentId);
      }
    }

    const parentDepth = index.nodeById.get(parentId)?.depth ?? 1;
    const standards = (index.standardsByNodeId.get(parentId) || []).filter(
      (st) => !onlyPending || st.status === 'pending' || st.status === 'stale',
    );
    for (const st of standards) {
      const stId = `std:${st.id}`;
      if (!addedNodes.has(stId)) {
        addedNodes.add(stId);
        const isPend = st.status === 'pending' || st.status === 'stale';
        const txt = `标准 · ${truncateLabel(formatJudgmentSummary(st.judgment), 14)}`;
        const w = estimateLeafPillWidth(txt);
        elements.push({
          data: {
            id: stId,
            rawStandardId: st.id,
            label: txt,
            bgColor: isPend ? '#FFF9EB' : '#EFFAF8',
            borderColor: isPend ? '#F59E0B' : '#00897B',
            textColor: isPend ? '#92400E' : '#00695C',
            pillWidth: w,
            depth: parentDepth + 1,
          },
          classes: isPend ? 'leaf-node standard-node node-warn' : 'leaf-node standard-node',
        });
        layoutNodes.push({
          id: stId,
          radius: Math.max(26, w / 2.6),
          depth: parentDepth + 1,
          group: 'basis',
          isRoot: false,
          childCount: 0,
          hasIssue: isPend,
          parentId,
        });
      }
      const seId = `sedge:${parentId}->${stId}`;
      if (!addedEdges.has(seId)) {
        addedEdges.add(seId);
        elements.push({
          data: { id: seId, source: parentId, target: stId, label: '单项标准' },
          classes: `leaf-edge show-edge-label ${st.status === 'pending' || st.status === 'stale' ? 'edge-warn' : ''}`.trim(),
        });
        layoutEdges.push({ source: parentId, target: stId });
      }
    }

    const rules = (index.rulesByNodeId.get(parentId) || []).filter(
      (rl) => !onlyPending || rl.status === 'pending' || rl.status === 'stale',
    );
    for (const rl of rules) {
      const rlId = `rule:${rl.id}`;
      const attachParent = standards[0] ? `std:${standards[0].id}` : parentId;
      if (!addedNodes.has(rlId)) {
        addedNodes.add(rlId);
        const isPend = rl.status === 'pending' || rl.status === 'stale';
        const txt = `规则 · ${truncateLabel(rl.llm_reason || rl.rule_type, 13)}`;
        const w = estimateLeafPillWidth(txt);
        elements.push({
          data: {
            id: rlId,
            rawRuleId: rl.id,
            label: txt,
            bgColor: '#FFF7ED',
            borderColor: isPend ? '#F59E0B' : '#D97706',
            textColor: '#9A3412',
            pillWidth: w,
            depth: parentDepth + 2,
          },
          classes: isPend ? 'leaf-node rule-node node-warn' : 'leaf-node rule-node',
        });
        layoutNodes.push({
          id: rlId,
          radius: Math.max(26, w / 2.6),
          depth: parentDepth + 2,
          group: 'basis',
          isRoot: false,
          childCount: 0,
          hasIssue: isPend,
          parentId: attachParent,
        });
      }
      const reId = `redge:${attachParent}->${rlId}`;
      if (!addedEdges.has(reId)) {
        addedEdges.add(reId);
        elements.push({
          data: { id: reId, source: attachParent, target: rlId, label: '组合规则' },
          classes: `leaf-edge show-edge-label ${rl.status === 'pending' || rl.status === 'stale' ? 'edge-warn' : ''}`.trim(),
        });
        layoutEdges.push({ source: attachParent, target: rlId });
      }
    }
  };

  for (const rid of index.rootIds) {
    pushRealNode(rid);
  }
  const primaryRoot = index.rootIds[0];

  const allHop1Pairs: { nodeId: string; rootId: string }[] = [];
  const seenHop1 = new Set<string>();
  for (const rid of index.rootIds) {
    for (const e of index.outEdgesByNode.get(rid) || []) {
      if (!index.rootSet.has(e.target) && !seenHop1.has(e.target)) {
        if (onlyPending && !e.has_issue && !hasPendingInSubtree(e.target)) continue;
        seenHop1.add(e.target);
        allHop1Pairs.push({ nodeId: e.target, rootId: rid });
      }
    }
    for (const e of index.inEdgesByNode.get(rid) || []) {
      if (!index.rootSet.has(e.source) && !seenHop1.has(e.source)) {
        if (onlyPending && !e.has_issue && !hasPendingInSubtree(e.source)) continue;
        seenHop1.add(e.source);
        allHop1Pairs.push({ nodeId: e.source, rootId: rid });
      }
    }
  }

  const curatedPairs = pickCuratedHop1Nodes(index, allHop1Pairs, CURATED_NODE_LIMIT);

  if (scopeMode.startsWith('label:')) {
    const activeLabel = scopeMode.slice(6);
    const targetNodes: string[] = [];
    for (const n of index.nodeById.values()) {
      if (index.rootSet.has(n.id)) continue;
      if (n.label !== activeLabel) continue;
      if (onlyPending && !hasPendingInSubtree(n.id)) continue;
      targetNodes.push(n.id);
    }

    for (const tid of targetNodes) {
      const path = findPathFromRoots(index, tid);
      if (path.length >= 2) {
        for (let i = 1; i < path.length; i += 1) {
          pushRealNode(path[i], path[i - 1]);
        }
      } else {
        pushRealNode(tid, primaryRoot);
      }
      expandChildrenOf(tid);
    }
    for (const nid of [...addedNodes]) {
      if (!index.rootSet.has(nid)) expandChildrenOf(nid);
    }
  } else {
    const chosenPairs = scopeMode === 'curated' && !onlyPending ? curatedPairs : allHop1Pairs;
    for (const { nodeId, rootId } of chosenPairs) {
      pushRealNode(nodeId, rootId);
      expandChildrenOf(nodeId);
    }
    for (const forcedId of forcedVisibleNodes) {
      const path = findPathFromRoots(index, forcedId);
      if (path.length >= 2) {
        for (let i = 1; i < path.length; i += 1) {
          pushRealNode(path[i], path[i - 1]);
        }
        expandChildrenOf(forcedId);
      }
    }
  }

  const visibleRealEdges = [...index.edgeById.values()].filter(
    (e) => addedNodes.has(e.source) && addedNodes.has(e.target),
  );
  const sparseMode = visibleRealEdges.length <= 32;

  for (const edge of visibleRealEdges) {
    if (addedEdges.has(edge.id)) continue;
    addedEdges.add(edge.id);

    const dir = edge.properties?.direction || edge.properties?.polarity;
    const shortLabel = dir ? `${edge.relation_display_name} · ${String(dir)}` : edge.relation_display_name;

    const classes = ['real-edge'];
    if (edge.depth >= 2) classes.push('edge-deep', 'show-edge-label');
    else if (sparseMode) classes.push('show-edge-label');
    if (edge.has_issue) classes.push('edge-warn');

    elements.push({
      data: {
        id: `edge:${edge.id}`,
        rawEdgeId: edge.id,
        source: edge.source,
        target: edge.target,
        label: shortLabel,
        relationType: edge.relation_type,
      },
      classes: classes.join(' '),
    });
    layoutEdges.push({ source: edge.source, target: edge.target });
  }

  return {
    elements,
    layoutNodes,
    layoutEdges,
    visibleRealCount,
    visibleEdgeCount: visibleRealEdges.length,
    totalHop1Count: allHop1Pairs.length,
    curatedCount: curatedPairs.length,
  };
}

/** Apple + Google 极简克制图谱样式表 */
export const CY_STYLESHEET: cytoscape.StylesheetStyle[] = [
  {
    selector: 'node.real-node',
    style: {
      'shape': 'ellipse',
      'width': 'data(nodeSize)',
      'height': 'data(nodeSize)',
      'background-color': 'data(bgColor)',
      'border-width': 2,
      'border-color': 'data(borderColor)',
      'label': 'data(label)',
      'color': '#FFFFFF',
      'font-family': '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Microsoft YaHei", sans-serif',
      'font-size': 11,
      'font-weight': 500,
      'text-valign': 'center',
      'text-halign': 'center',
      'text-wrap': 'wrap',
      'text-max-width': 'data(textMaxW)',
      'line-height': 1.24,
      'overlay-padding': 5,
    },
  },
  {
    selector: 'node.root-node',
    style: {
      'border-width': 5,
      'border-color': '#D6E9FF',
      'font-size': 13,
      'font-weight': 600,
      'line-height': 1.28,
      'z-index': 30,
    },
  },
  {
    selector: 'node.has-children',
    style: {
      'border-width': 4,
      'border-style': 'double',
      'border-color': '#FFFFFF',
      'font-weight': 600,
    },
  },
  {
    selector: 'node.is-expanded',
    style: {
      'border-width': 3.5,
      'border-color': '#1D1D1F',
      'font-weight': 600,
    },
  },
  {
    selector: 'node.node-warn',
    style: {
      'border-width': 3.5,
      'border-style': 'solid',
      'border-color': '#F59E0B',
    },
  },
  {
    selector: 'node.node-error',
    style: {
      'border-width': 3.5,
      'border-style': 'solid',
      'border-color': '#EF4444',
    },
  },
  {
    selector: 'node.leaf-node',
    style: {
      'shape': 'round-rectangle',
      'width': 'data(pillWidth)',
      'height': 32,
      'background-color': 'data(bgColor)',
      'border-width': 1.4,
      'border-color': 'data(borderColor)',
      'label': 'data(label)',
      'color': 'data(textColor)',
      'font-family': '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif',
      'font-size': 11,
      'font-weight': 500,
      'text-valign': 'center',
      'text-halign': 'center',
    },
  },
  {
    selector: 'edge.real-edge',
    style: {
      'width': 1.2,
      'line-color': '#D2D2D7',
      'opacity': 0.72,
      'target-arrow-color': '#AEAEB2',
      'target-arrow-shape': 'triangle',
      'arrow-scale': 0.65,
      'curve-style': 'bezier',
      'control-point-step-size': 28,
      'label': '',
      'font-family': '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif',
      'font-size': 10,
      'color': '#6E6E73',
      'text-rotation': 'autorotate',
      'text-background-color': '#FBFBFD',
      'text-background-opacity': 0.94,
      'text-background-padding': '2.5px',
      'text-background-shape': 'roundrectangle',
      'overlay-padding': 6,
    },
  },
  {
    selector: 'edge.show-edge-label',
    style: {
      'label': 'data(label)',
    },
  },
  {
    selector: 'edge.edge-deep',
    style: {
      'width': 1.7,
      'line-color': '#93C5FD',
      'target-arrow-color': '#0071E3',
      'opacity': 0.92,
      'color': '#0066CC',
      'font-weight': 500,
    },
  },
  {
    selector: 'edge.leaf-edge',
    style: {
      'width': 1.4,
      'line-color': '#99DFD8',
      'target-arrow-color': '#00897B',
      'target-arrow-shape': 'triangle',
      'arrow-scale': 0.65,
      'curve-style': 'bezier',
      'label': 'data(label)',
      'font-size': 10,
      'color': '#00695C',
      'text-rotation': 'autorotate',
      'text-background-color': '#FBFBFD',
      'text-background-opacity': 0.94,
      'text-background-padding': '2px',
    },
  },
  {
    selector: 'edge.edge-warn',
    style: {
      'width': 1.8,
      'line-color': '#F59E0B',
      'target-arrow-color': '#D97706',
      'line-style': 'dashed',
      'opacity': 0.9,
    },
  },
  {
    selector: 'node:selected',
    style: {
      'border-width': 4,
      'border-color': '#1D1D1F',
      'overlay-color': '#0071E3',
      'overlay-opacity': 0.14,
      'z-index': 45,
    },
  },
  {
    selector: 'edge:selected',
    style: {
      'width': 2.5,
      'line-color': '#0071E3',
      'target-arrow-color': '#0071E3',
      'opacity': 1,
      'label': 'data(label)',
      'color': '#0066CC',
      'font-weight': 600,
      'z-index': 45,
    },
  },
  {
    selector: '.is-dimmed',
    style: {
      'opacity': 0.16,
    },
  },
  {
    selector: 'edge.is-highlighted',
    style: {
      'opacity': 1,
      'width': 2.2,
      'line-color': '#0071E3',
      'target-arrow-color': '#0071E3',
      'label': 'data(label)',
      'color': '#0066CC',
      'font-weight': 600,
      'z-index': 38,
    },
  },
  {
    selector: 'node.is-highlighted',
    style: {
      'opacity': 1,
      'z-index': 38,
    },
  },
  {
    selector: '.search-hit',
    style: {
      'border-width': 4,
      'border-color': '#0071E3',
      'overlay-color': '#0071E3',
      'overlay-opacity': 0.22,
      'z-index': 42,
    },
  },
];
