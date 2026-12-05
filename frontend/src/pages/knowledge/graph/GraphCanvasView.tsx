import {
  AimOutlined,
  ExpandOutlined,
  MinusOutlined,
  PlusOutlined,
  ShrinkOutlined,
} from '@ant-design/icons';
import { Tooltip } from 'antd';
import cytoscape, { type Core, type ElementDefinition } from 'cytoscape';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  computeNeo4jLayout,
  type LayoutEdgeInput,
  type LayoutNodeInput,
  type Point2D,
} from './neo4jLayout';
import {
  countExpandableChildren,
  findPathFromRoots,
  formatJudgmentSummary,
  getNodeVisual,
  LABEL_CLINICAL_ORDER,
  type InspectorSelection,
  type SubgraphIndex,
} from './panoramaTypes';

const DEFAULT_READABLE_ZOOM = 0.94;
const MIN_AUTO_ZOOM = 0.78;
const MAX_AUTO_ZOOM = 1.05;
/** 疏朗首屏默认精选节点上限（类似 Neo4j Browser 官方默认 LIMIT 25，保证充裕留白） */
const CURATED_NODE_LIMIT = 24;
/** 只有 1-hop 节点总数超过此阈值时才启用「精选 / 全部」分档，小病种直接全显 */
const CURATED_TRIGGER_THRESHOLD = 28;
const DRAWER_WIDTH_PX = 392;

type GraphScopeMode = 'curated' | 'all' | `label:${string}`;

function truncateLabel(text: string, maxLen: number): string {
  const s = (text || '').trim();
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

/** 按中文/英文视觉宽度精确折行，确保文字稳稳落在 Neo4j 圆球内部、绝不碰边溢出 */
function wrapCircleText(raw: string, maxUnitsPerLine: number, maxLines: number): string {
  const s = (raw || '').trim();
  if (!s) return '';
  const lines: string[] = [];
  let cur = '';
  let units = 0;

  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    const w = ch.charCodeAt(0) > 255 ? 1 : 0.56;
    if (units + w > maxUnitsPerLine && cur.length > 0) {
      if (lines.length === maxLines - 1) {
        // 最后一行还有剩余字符，末尾优雅截断
        cur = cur.length > 1 ? `${cur.slice(0, -1)}…` : `${cur}…`;
        lines.push(cur);
        return lines.join('\n');
      }
      lines.push(cur);
      cur = ch;
      units = w;
    } else {
      cur += ch;
      units += w;
    }
  }
  if (cur) lines.push(cur);
  return lines.join('\n');
}

/** 格式化圆球内部文字：干净居中自动折行、不碰圆形边界，带下级时末行清晰展示 +N / − */
function formatCircleLabel(name: string, isRoot: boolean, childCount: number, isExpanded: boolean): string {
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

/**
 * 为大病种精选 ~24 个最具临床代表性的 1-hop 核心节点：
 * 1) 优先纳入治疗方案等带下级节点的枢纽（方便直接双击向下钻取链路）；
 * 2) 再按临床类别轮询选取各维度代表节点（每类优先挑待审项），做到既全面又极度疏朗。
 */
function pickCuratedHop1Nodes(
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

  // 按节点类别分桶并做组内优先级排序（带下级 > 待审 > 名称）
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

  // 第一轮：优先放入所有「治疗方案」节点（完整体现 疾病 → 方案 → 药品/检验/检查 骨架）
  for (const planLbl of ['TREATMENT_PALN', 'TreatmentPlan']) {
    for (const nid of byLabel.get(planLbl) || []) {
      add(nid);
    }
  }

  // 第二轮：再从其余类别中优先吸纳带下级子节点的枢纽（最多补到 10 个，防单类垄断）
  const hubs = hop1Pairs
    .map((p) => p.nodeId)
    .filter((id) => !pickedSet.has(id) && countExpandableChildren(index, id) > 0)
    .sort((a, b) => countExpandableChildren(index, b) - countExpandableChildren(index, a));
  for (const hid of hubs) {
    if (picked.length >= 10) break;
    add(hid);
  }

  // 第三轮：按临床类别顺序轮询抽取，让每个重要类别在首屏都有清晰代表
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

interface GraphBuildOutput {
  elements: ElementDefinition[];
  layoutNodes: LayoutNodeInput[];
  layoutEdges: LayoutEdgeInput[];
  visibleRealCount: number;
  visibleEdgeCount: number;
  totalHop1Count: number;
  curatedCount: number;
}

/**
 * 构建纯粹的 Neo4j 真实节点图谱（支持「精选疏朗首屏 / 铺开全部 / 单类聚焦」三种清爽模式）
 */
function buildPureNeo4jGraph(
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

  // 1. 放根病种节点
  for (const rid of index.rootIds) {
    pushRealNode(rid);
  }
  const primaryRoot = index.rootIds[0];

  // 收集全部 1-hop 候选节点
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

  // 2. 按当前视图范围铺开节点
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
    // 搜索命中或外部跳转定位到的节点，即使不在默认精选里也自动并入展示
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

  // 3. 收集所有两端均可见的真实关系边
  const visibleRealEdges = [...index.edgeById.values()].filter(
    (e) => addedNodes.has(e.source) && addedNodes.has(e.target),
  );
  // 疏朗视图（<= 32 条边，如默认精选 24 或单类筛选）直接显示清晰关系名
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
const CY_STYLESHEET: cytoscape.StylesheetStyle[] = [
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

interface GraphCanvasViewProps {
  index: SubgraphIndex;
  onlyPending: boolean;
  inspectorOpen: boolean;
  searchKeyword: string;
  selection: InspectorSelection;
  onSelect: (sel: InspectorSelection) => void;
  focusSignal: { token: number; kind: 'node' | 'edge' | 'standard' | 'rule'; id: string; anchorNodeId?: string } | null;
  expandCommand: { token: number; nodeId: string; action: 'expand' | 'collapse' | 'expand_external' } | null;
  onExpandExternalNode: (nodeId: string) => Promise<void>;
}

export function GraphCanvasView({
  index,
  onlyPending,
  inspectorOpen,
  searchKeyword,
  selection,
  onSelect,
  focusSignal,
  expandCommand,
  onExpandExternalNode,
}: GraphCanvasViewProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const pinnedPositionsRef = useRef<Map<string, Point2D>>(new Map());
  const rootKeyRef = useRef<string>('');
  const inspectorOpenRef = useRef(inspectorOpen);
  inspectorOpenRef.current = inspectorOpen;

  const pendingFocusAfterRenderRef = useRef<{ type: 'root' | 'node' | 'fit_readable'; nodeId?: string }>({
    type: 'fit_readable',
  });

  const [scopeMode, setScopeMode] = useState<GraphScopeMode>('curated');
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(() => new Set());
  const [expandedExternalNodes, setExpandedExternalNodes] = useState<Set<string>>(() => new Set());
  const [forcedVisibleNodes, setForcedVisibleNodes] = useState<Set<string>>(() => new Set());

  const rootSignature = index.rootIds.join(',');
  useEffect(() => {
    if (rootKeyRef.current !== rootSignature) {
      rootKeyRef.current = rootSignature;
      pinnedPositionsRef.current = new Map();
      setScopeMode('curated');
      setExpandedNodes(new Set());
      setExpandedExternalNodes(new Set());
      setForcedVisibleNodes(new Set());
      pendingFocusAfterRenderRef.current = { type: 'fit_readable' };
    }
  }, [rootSignature]);

  // 顶部 Neo4j 完整类别胶囊数据（自动折行全显，零截断）
  const labelPills = useMemo(() => {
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
  }, [index, onlyPending]);

  // 开启「仅看待审」时自动展开含待审深层节点的路径
  useEffect(() => {
    if (!onlyPending) return;
    const nextNodes = new Set<string>();
    for (const item of index.pendingQueue) {
      if (!item.anchorNodeId) continue;
      const path = findPathFromRoots(index, item.anchorNodeId);
      for (let i = 1; i < path.length - 1; i += 1) {
        nextNodes.add(path[i]);
      }
      if (item.kind === 'standard' || item.kind === 'rule') {
        nextNodes.add(item.anchorNodeId);
      }
    }
    setExpandedNodes(nextNodes);
    pendingFocusAfterRenderRef.current = { type: 'fit_readable' };
  }, [onlyPending, index]);

  // 响应右侧抽屉的「展开下级 / 收起下级 / 跨病种关联」指令
  const lastCmdTokenRef = useRef<number>(0);
  useEffect(() => {
    if (!expandCommand || expandCommand.token === lastCmdTokenRef.current) return;
    lastCmdTokenRef.current = expandCommand.token;
    const { nodeId, action } = expandCommand;
    if (action === 'expand') {
      pendingFocusAfterRenderRef.current = { type: 'node', nodeId };
      setExpandedNodes((prev) => new Set(prev).add(nodeId));
    } else if (action === 'collapse') {
      pendingFocusAfterRenderRef.current = { type: 'node', nodeId };
      setExpandedNodes((prev) => {
        const next = new Set(prev);
        next.delete(nodeId);
        return next;
      });
    } else if (action === 'expand_external') {
      void onExpandExternalNode(nodeId).then(() => {
        pendingFocusAfterRenderRef.current = { type: 'node', nodeId };
        setExpandedExternalNodes((prev) => new Set(prev).add(nodeId));
        setExpandedNodes((prev) => new Set(prev).add(nodeId));
      });
    }
  }, [expandCommand, onExpandExternalNode]);

  /** 计算考虑右侧抽屉宽度的居中平移量（确保选中/展开节点绝不被抽屉遮挡） */
  const panToModelCenter = useCallback((cy: Core, modelX: number, modelY: number, zoom: number, animate: boolean) => {
    const w = cy.width();
    const h = cy.height();
    const visibleW = inspectorOpenRef.current ? Math.max(360, w - DRAWER_WIDTH_PX) : w;
    const targetPan = {
      x: visibleW / 2 - modelX * zoom,
      y: h / 2 - modelY * zoom,
    };
    if (animate) {
      cy.animate({
        zoom,
        pan: targetPan,
        duration: 300,
        easing: 'ease-out-cubic',
      });
    } else {
      cy.viewport({ zoom, pan: targetPan });
    }
  }, []);

  /** 清晰可读的相机定位：小图/精选图完美铺满留白；全量大图锁定 1:1 清晰字号并居中主病种 */
  const focusCamera = useCallback(
    (cy: Core, mode: 'root' | 'node' | 'fit_readable', targetNodeId?: string, animate = true) => {
      if (cy.nodes().length === 0) return;
      const w = cy.width();
      const h = cy.height();
      if (w <= 0 || h <= 0) return;
      const visibleW = inspectorOpenRef.current ? Math.max(360, w - DRAWER_WIDTH_PX) : w;

      if (mode === 'node' && targetNodeId) {
        const target = cy.getElementById(targetNodeId);
        if (target.length > 0) {
          const hood = target.closedNeighborhood().nodes();
          const bb = hood.boundingBox({});
          const pad = 110;
          const fitZoom =
            bb.w > 0 && bb.h > 0
              ? Math.min((visibleW - pad) / bb.w, (h - pad) / bb.h)
              : DEFAULT_READABLE_ZOOM;
          const nextZoom = Math.max(MIN_AUTO_ZOOM, Math.min(MAX_AUTO_ZOOM, fitZoom));
          const cx = (bb.x1 + bb.x2) / 2;
          const cyPos = (bb.y1 + bb.y2) / 2;
          panToModelCenter(cy, cx, cyPos, nextZoom, animate);
          return;
        }
      }

      const bb = cy.nodes().boundingBox({});
      const fitZoom =
        bb.w > 0 && bb.h > 0
          ? Math.min((visibleW - 104) / bb.w, (h - 96) / bb.h)
          : DEFAULT_READABLE_ZOOM;

      if (mode !== 'root' && fitZoom >= MIN_AUTO_ZOOM) {
        const clampedZoom = Math.min(MAX_AUTO_ZOOM, fitZoom);
        panToModelCenter(cy, (bb.x1 + bb.x2) / 2, (bb.y1 + bb.y2) / 2, clampedZoom, animate);
      } else {
        const primaryRootEl = cy.nodes('.root-node').first();
        const anchorPos =
          primaryRootEl.length > 0
            ? primaryRootEl.position()
            : { x: (bb.x1 + bb.x2) / 2, y: (bb.y1 + bb.y2) / 2 };
        panToModelCenter(cy, anchorPos.x, anchorPos.y, DEFAULT_READABLE_ZOOM, animate);
      }
    },
    [panToModelCenter],
  );

  // 搜索自动展开对应节点路径并居中到清晰 1:1
  const lastSearchRef = useRef<string>('');
  useEffect(() => {
    const kw = searchKeyword.trim().toLowerCase();
    if (kw === lastSearchRef.current) return;
    lastSearchRef.current = kw;
    const cy = cyRef.current;
    if (!kw) {
      cy?.elements().removeClass('search-hit');
      return;
    }
    const hits: string[] = [];
    for (const n of index.nodeById.values()) {
      if (n.name.toLowerCase().includes(kw) || n.code.toLowerCase().includes(kw)) {
        hits.push(n.id);
      }
    }
    if (hits.length === 0) return;

    if (scopeMode.startsWith('label:')) {
      const curLbl = scopeMode.slice(6);
      if (!hits.some((id) => index.nodeById.get(id)?.label === curLbl)) {
        setScopeMode('curated');
      }
    }
    const nextNodes = new Set(expandedNodes);
    const nextForced = new Set(forcedVisibleNodes);
    for (const hid of hits.slice(0, 8)) {
      nextForced.add(hid);
      const path = findPathFromRoots(index, hid);
      for (let i = 1; i < path.length - 1; i += 1) {
        nextNodes.add(path[i]);
      }
    }
    setForcedVisibleNodes(nextForced);
    setExpandedNodes(nextNodes);
    window.setTimeout(() => {
      const inst = cyRef.current;
      if (!inst) return;
      inst.elements().removeClass('search-hit');
      const matched = inst.nodes().filter((n) => hits.includes(n.id()));
      matched.addClass('search-hit');
      if (matched.length > 0) {
        const first = matched[0];
        const p = first.position();
        panToModelCenter(inst, p.x, p.y, Math.max(DEFAULT_READABLE_ZOOM, Math.min(1.08, inst.zoom())), true);
      }
    }, 340);
  }, [searchKeyword, index]); // eslint-disable-line react-hooks/exhaustive-deps

  // 响应从「全部节点」或「待审队列」点击定位
  const lastFocusTokenRef = useRef<number>(0);
  useEffect(() => {
    if (!focusSignal || focusSignal.token === lastFocusTokenRef.current) return;
    lastFocusTokenRef.current = focusSignal.token;
    const anchorId = focusSignal.anchorNodeId;
    if (anchorId) {
      const anchorNode = index.nodeById.get(anchorId);
      if (scopeMode.startsWith('label:') && anchorNode && anchorNode.label !== scopeMode.slice(6)) {
        setScopeMode('curated');
      }
      setForcedVisibleNodes((prev) => new Set(prev).add(anchorId));
      const path = findPathFromRoots(index, anchorId);
      setExpandedNodes((prev) => {
        const next = new Set(prev);
        for (let i = 1; i < path.length - 1; i += 1) next.add(path[i]);
        if (focusSignal.kind === 'standard' || focusSignal.kind === 'rule') {
          next.add(anchorId);
        }
        return next;
      });
    }
    window.setTimeout(() => {
      const cy = cyRef.current;
      if (!cy) return;
      const targetElId =
        focusSignal.kind === 'node'
          ? focusSignal.id
          : focusSignal.kind === 'edge'
            ? `edge:${focusSignal.id}`
            : focusSignal.kind === 'standard'
              ? `std:${focusSignal.id}`
              : `rule:${focusSignal.id}`;
      const el = cy.getElementById(targetElId);
      if (el.length > 0) {
        cy.elements().unselect();
        el.select();
        const bb = el.boundingBox({});
        panToModelCenter(
          cy,
          (bb.x1 + bb.x2) / 2,
          (bb.y1 + bb.y2) / 2,
          Math.max(DEFAULT_READABLE_ZOOM, Math.min(1.08, cy.zoom())),
          true,
        );
      }
    }, 340);
  }, [focusSignal, index, scopeMode, panToModelCenter]);

  const built = useMemo(
    () =>
      buildPureNeo4jGraph(
        index,
        expandedNodes,
        expandedExternalNodes,
        forcedVisibleNodes,
        scopeMode,
        onlyPending,
      ),
    [index, expandedNodes, expandedExternalNodes, forcedVisibleNodes, scopeMode, onlyPending],
  );

  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  // 初始化 Cytoscape 实例 + 容器尺寸监听（修复切页回来偶发尺寸延迟）
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const cy = cytoscape({
      container: el,
      elements: [],
      style: CY_STYLESHEET,
      minZoom: 0.16,
      maxZoom: 2.4,
      wheelSensitivity: 0.22,
      boxSelectionEnabled: false,
    });
    cyRef.current = cy;

    const ro = new ResizeObserver(() => {
      if (cyRef.current) {
        cyRef.current.resize();
      }
    });
    ro.observe(el);

    cy.on('mouseover', 'node', (evt) => {
      const node = evt.target;
      const focus = node.closedNeighborhood();
      cy.elements().addClass('is-dimmed');
      focus.removeClass('is-dimmed').addClass('is-highlighted');
    });
    cy.on('mouseout', 'node', () => {
      cy.elements().removeClass('is-dimmed is-highlighted');
    });
    cy.on('mouseover', 'edge', (evt) => {
      const edge = evt.target;
      const focus = edge.connectedNodes().union(edge);
      cy.elements().addClass('is-dimmed');
      focus.removeClass('is-dimmed').addClass('is-highlighted');
    });
    cy.on('mouseout', 'edge', () => {
      cy.elements().removeClass('is-dimmed is-highlighted');
    });

    cy.on('dragfree', 'node', (evt) => {
      const node = evt.target;
      const p = node.position();
      pinnedPositionsRef.current.set(node.id(), { x: p.x, y: p.y });
    });

    cy.on('tap', 'node', (evt) => {
      const node = evt.target;
      const id = node.id();
      if (node.hasClass('standard-node')) {
        onSelectRef.current({ kind: 'standard', id: String(node.data('rawStandardId')) });
        return;
      }
      if (node.hasClass('rule-node')) {
        onSelectRef.current({ kind: 'rule', id: String(node.data('rawRuleId')) });
        return;
      }
      onSelectRef.current({ kind: 'node', id });
    });

    cy.on('dbltap', 'node.real-node', (evt) => {
      const node = evt.target;
      const id = node.id();
      if (node.data('isRoot')) return;
      const childCount = Number(node.data('childCount') || 0);
      if (childCount === 0) return;
      pendingFocusAfterRenderRef.current = { type: 'node', nodeId: id };
      setExpandedNodes((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
    });

    cy.on('tap', 'edge.real-edge', (evt) => {
      const rawId = String(evt.target.data('rawEdgeId') || '');
      if (rawId) onSelectRef.current({ kind: 'edge', id: rawId });
    });

    cy.on('tap', (evt) => {
      if (evt.target === cy) {
        onSelectRef.current({ kind: 'none' });
      }
    });

    return () => {
      ro.disconnect();
      cy.destroy();
      cyRef.current = null;
    };
  }, []);

  // 同步图谱元素 + 零重叠 Neo4j 布局动画
  const hasInitialRenderRef = useRef(false);
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;

    const positions = computeNeo4jLayout(
      built.layoutNodes,
      built.layoutEdges,
      pinnedPositionsRef.current,
    );

    const nextNodeIds = new Set<string>();
    const nextEdgeIds = new Set<string>();
    for (const el of built.elements) {
      const id = String(el.data.id);
      if ('source' in el.data && 'target' in el.data) nextEdgeIds.add(id);
      else nextNodeIds.add(id);
    }

    const parentLookup = new Map<string, string>();
    for (const ln of built.layoutNodes) {
      if (ln.parentId) parentLookup.set(ln.id, ln.parentId);
    }

    const prevCount = cy.nodes().length;
    const isInitial = prevCount === 0 || !hasInitialRenderRef.current;

    cy.batch(() => {
      cy.edges().forEach((e) => {
        if (!nextEdgeIds.has(e.id())) e.remove();
      });
      cy.nodes().forEach((n) => {
        if (!nextNodeIds.has(n.id())) n.remove();
      });

      for (const el of built.elements) {
        if ('source' in el.data && 'target' in el.data) continue;
        const id = String(el.data.id);
        const existing = cy.getElementById(id);
        const targetPos = positions.get(id) || { x: 0, y: 0 };

        if (existing.length > 0) {
          existing.data(el.data);
          existing.classes(el.classes || '');
        } else {
          const pid = parentLookup.get(id);
          const pEl = pid ? cy.getElementById(pid) : undefined;
          const spawnPos = !isInitial && pEl && pEl.length > 0 ? { ...pEl.position() } : targetPos;
          cy.add({ ...el, position: spawnPos });
        }
      }

      for (const el of built.elements) {
        if (!('source' in el.data && 'target' in el.data)) continue;
        const id = String(el.data.id);
        const existing = cy.getElementById(id);
        if (existing.length > 0) {
          existing.data(el.data);
          existing.classes(el.classes || '');
        } else {
          cy.add(el);
        }
      }
    });

    if (isInitial) {
      cy.nodes().forEach((n) => {
        const p = positions.get(n.id());
        if (p) n.position(p);
      });
      hasInitialRenderRef.current = true;
      window.setTimeout(() => {
        const inst = cyRef.current;
        if (!inst) return;
        inst.resize();
        const req = pendingFocusAfterRenderRef.current;
        focusCamera(inst, req.type, req.nodeId, false);
      }, 30);
    } else {
      cy.nodes().forEach((n) => {
        const p = positions.get(n.id());
        if (p) {
          n.stop(true, false);
          n.animate({ position: p }, { duration: 260, easing: 'ease-out-cubic' });
        }
      });
      const req = pendingFocusAfterRenderRef.current;
      window.setTimeout(() => {
        const inst = cyRef.current;
        if (!inst) return;
        focusCamera(inst, req.type, req.nodeId, true);
      }, 280);
    }
  }, [built, focusCamera]);

  // 同步外部 selection 高亮
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    if (selection.kind === 'none') {
      cy.elements().unselect();
      return;
    }
    const targetId =
      selection.kind === 'node'
        ? selection.id
        : selection.kind === 'edge'
          ? `edge:${selection.id}`
          : selection.kind === 'standard'
            ? `std:${selection.id}`
            : selection.kind === 'rule'
              ? `rule:${selection.id}`
              : '';
    if (!targetId) return;
    const el = cy.getElementById(targetId);
    if (el.length > 0 && !el.selected()) {
      cy.elements().unselect();
      el.select();
    }
  }, [selection]);

  const handleSelectScope = useCallback((next: GraphScopeMode) => {
    pinnedPositionsRef.current = new Map();
    setExpandedNodes(new Set());
    setExpandedExternalNodes(new Set());
    setForcedVisibleNodes(new Set());
    setScopeMode((prev) => {
      // 再次点击当前激活的「全部」或单个类别胶囊，静默回到疏朗默认首屏
      if (prev === next && (next === 'all' || next.startsWith('label:'))) {
        pendingFocusAfterRenderRef.current = { type: 'fit_readable' };
        return 'curated';
      }
      pendingFocusAfterRenderRef.current = { type: next === 'all' ? 'root' : 'fit_readable' };
      return next;
    });
  }, []);

  const handleZoomIn = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.animate({
      zoom: {
        level: Math.min(2.4, cy.zoom() * 1.24),
        renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
      },
      duration: 180,
    });
  }, []);

  const handleZoomOut = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.animate({
      zoom: {
        level: Math.max(0.16, cy.zoom() * 0.8),
        renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
      },
      duration: 180,
    });
  }, []);

  const handleResetCenter = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    focusCamera(cy, scopeMode === 'all' ? 'root' : 'fit_readable', undefined, true);
  }, [focusCamera, scopeMode]);

  const handleFitOverview = useCallback(() => {
    const cy = cyRef.current;
    if (!cy || cy.nodes().length === 0) return;
    cy.animate({
      fit: { eles: cy.nodes(), padding: 48 },
      duration: 320,
      easing: 'ease-out-cubic',
    });
  }, []);

  const handleCollapseAll = useCallback(() => {
    pinnedPositionsRef.current = new Map();
    pendingFocusAfterRenderRef.current = { type: scopeMode === 'all' ? 'root' : 'fit_readable' };
    setExpandedNodes(new Set());
    setExpandedExternalNodes(new Set());
  }, [scopeMode]);

  const hasCuratedSplit = built.totalHop1Count > CURATED_TRIGGER_THRESHOLD && !onlyPending;

  return (
    <div className="pano-stage">
      {/* 完整展示全部节点类别胶囊（自动折行、绝不截断；大病种默认静默展示疏朗视图，不露出「精选」胶囊） */}
      <div className="pano-label-strip">
        <div className="pano-label-pills">
          <button
            type="button"
            title={
              hasCuratedSplit
                ? scopeMode === 'all'
                  ? '再次点击恢复疏朗默认视图'
                  : '展开该病种关联的全部节点'
                : '展示该病种关联的全部节点'
            }
            className={`pano-label-pill ${
              hasCuratedSplit
                ? scopeMode === 'all'
                  ? 'is-active'
                  : ''
                : scopeMode === 'curated' || scopeMode === 'all'
                  ? 'is-active'
                  : ''
            }`}
            onClick={() => handleSelectScope(hasCuratedSplit ? 'all' : 'curated')}
          >
            <span>全部</span>
            <span className="pano-label-count">{labelPills.totalNonRoot}</span>
          </button>

          <span className="pano-strip-sep" />

          {labelPills.items.map((item) => {
            const key: GraphScopeMode = `label:${item.label}`;
            const active = scopeMode === key;
            return (
              <button
                key={item.label}
                type="button"
                className={`pano-label-pill ${active ? 'is-active' : ''}`}
                onClick={() => handleSelectScope(key)}
              >
                <span
                  className="pano-label-dot"
                  style={{ background: active ? '#ffffff' : item.color }}
                />
                <span>{item.shortName}</span>
                <span className="pano-label-count">{item.count}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 100% 全宽纯净图谱画布 */}
      <div ref={containerRef} className="pano-cy-container" />

      {/* 左下角极简磨砂缩放控制胶囊（绝不被右侧抽屉或右下角悬浮球遮挡） */}
      <div className="pano-zoom-dock">
        {expandedNodes.size > 0 && (
          <>
            <Tooltip title="收起全部已展开下级节点">
              <button type="button" className="pano-zoom-btn pano-zoom-text-btn" onClick={handleCollapseAll}>
                <ShrinkOutlined />
                <span>收起</span>
              </button>
            </Tooltip>
            <span className="pano-zoom-sep" />
          </>
        )}
        <Tooltip title="放大">
          <button type="button" className="pano-zoom-btn" onClick={handleZoomIn} aria-label="放大">
            <PlusOutlined />
          </button>
        </Tooltip>
        <Tooltip title="缩小">
          <button type="button" className="pano-zoom-btn" onClick={handleZoomOut} aria-label="缩小">
            <MinusOutlined />
          </button>
        </Tooltip>
        <span className="pano-zoom-sep" />
        <Tooltip title="回到舒适视角">
          <button type="button" className="pano-zoom-btn" onClick={handleResetCenter} aria-label="回到中心">
            <AimOutlined />
          </button>
        </Tooltip>
        <Tooltip title={`鸟瞰当前画布 (${built.visibleRealCount} 节点)`}>
          <button type="button" className="pano-zoom-btn" onClick={handleFitOverview} aria-label="查看全局">
            <ExpandOutlined />
          </button>
        </Tooltip>
      </div>
    </div>
  );
}
