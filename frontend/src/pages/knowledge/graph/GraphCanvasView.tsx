import {
  AimOutlined,
  ExpandOutlined,
  MinusOutlined,
  PlusOutlined,
  ShrinkOutlined,
} from '@ant-design/icons';
import { Tooltip } from 'antd';
import cytoscape, { type Core } from 'cytoscape';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  buildLabelPills,
  buildPureNeo4jGraph,
  CURATED_TRIGGER_THRESHOLD,
  CY_STYLESHEET,
  type GraphScopeMode,
} from './neo4jGraphModel';
import { computeNeo4jLayout, type Point2D } from './neo4jLayout';
import {
  findPathFromRoots,
  type InspectorSelection,
  type SubgraphIndex,
} from './panoramaTypes';

const DEFAULT_READABLE_ZOOM = 0.94;
const MIN_AUTO_ZOOM = 0.7;
const MAX_AUTO_ZOOM = 1.05;
const DRAWER_WIDTH_PX = 392;
/** 初始精选视角轻微上移，保持视觉居中 */
const INITIAL_VERTICAL_OFFSET_PX = -10;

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
  /** 右侧悬浮抽屉插槽：严格挂载在胶囊条下方、画布区域内，绝不压住顶部类别胶囊 */
  drawerSlot?: React.ReactNode;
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
  drawerSlot,
}: GraphCanvasViewProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const pinnedPositionsRef = useRef<Map<string, Point2D>>(new Map());
  const rootSignature = index.rootIds.join(',');
  const rootKeyRef = useRef<string>(rootSignature);
  const inspectorOpenRef = useRef(inspectorOpen);
  inspectorOpenRef.current = inspectorOpen;

  // 一次性相机聚焦指令：仅在真正完成定位（容器尺寸就绪）后才消费置空，
  // 既防止首屏二次渲染清掉定时器导致节点卡在左上角 (0,0)，又确保抽屉刷新时不跳镜头
  const pendingFocusAfterRenderRef = useRef<{
    type: 'root' | 'node' | 'fit_readable';
    nodeId?: string;
    verticalOffset?: number;
  } | null>({ type: 'fit_readable', verticalOffset: INITIAL_VERTICAL_OFFSET_PX });

  const [scopeMode, setScopeMode] = useState<GraphScopeMode>('curated');
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(() => new Set());
  const [expandedExternalNodes, setExpandedExternalNodes] = useState<Set<string>>(() => new Set());
  const [forcedVisibleNodes, setForcedVisibleNodes] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    if (rootKeyRef.current !== rootSignature) {
      rootKeyRef.current = rootSignature;
      pinnedPositionsRef.current = new Map();
      setScopeMode('curated');
      setExpandedNodes(new Set());
      setExpandedExternalNodes(new Set());
      setForcedVisibleNodes(new Set());
      pendingFocusAfterRenderRef.current = {
        type: 'fit_readable',
        verticalOffset: INITIAL_VERTICAL_OFFSET_PX,
      };
    }
  }, [rootSignature]);

  const labelPills = useMemo(() => buildLabelPills(index, onlyPending), [index, onlyPending]);

  // 开启「仅看待审」时自动展开含待审深层节点的路径
  const prevOnlyPendingRef = useRef(onlyPending);
  useEffect(() => {
    const toggledOn = onlyPending && !prevOnlyPendingRef.current;
    prevOnlyPendingRef.current = onlyPending;
    if (!toggledOn) return;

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

  /** 计算考虑右侧抽屉宽度与底部避让的居中平移量 */
  const panToModelCenter = useCallback(
    (cy: Core, modelX: number, modelY: number, zoom: number, animate: boolean, verticalOffset = 0) => {
      const w = cy.width();
      const h = cy.height();
      const visibleW = inspectorOpenRef.current ? Math.max(360, w - DRAWER_WIDTH_PX) : w;
      const targetPan = {
        x: visibleW / 2 - modelX * zoom,
        y: h / 2 + verticalOffset - modelY * zoom,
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
    },
    [],
  );

  /** 清晰可读的相机定位：小图/精选图完美留白铺满；全量大图锁定 1:1 清晰字号并居中主病种 */
  const focusCamera = useCallback(
    (
      cy: Core,
      mode: 'root' | 'node' | 'fit_readable',
      targetNodeId?: string,
      animate = true,
      verticalOffset = 0,
    ): boolean => {
      if (cy.nodes().length === 0) return false;
      const w = cy.width();
      const h = cy.height();
      if (w <= 0 || h <= 0) return false;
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
          panToModelCenter(cy, (bb.x1 + bb.x2) / 2, (bb.y1 + bb.y2) / 2, nextZoom, animate, 0);
          return true;
        }
      }

      const bb = cy.nodes().boundingBox({});
      const fitZoom =
        bb.w > 0 && bb.h > 0
          ? Math.min((visibleW - 72) / bb.w, (h - 64) / bb.h)
          : DEFAULT_READABLE_ZOOM;

      if (mode !== 'root' && fitZoom >= MIN_AUTO_ZOOM) {
        const clampedZoom = Math.min(MAX_AUTO_ZOOM, fitZoom);
        panToModelCenter(
          cy,
          (bb.x1 + bb.x2) / 2,
          (bb.y1 + bb.y2) / 2,
          clampedZoom,
          animate,
          verticalOffset,
        );
      } else {
        const primaryRootEl = cy.nodes('.root-node').first();
        const anchorPos =
          primaryRootEl.length > 0
            ? primaryRootEl.position()
            : { x: (bb.x1 + bb.x2) / 2, y: (bb.y1 + bb.y2) / 2 };
        panToModelCenter(cy, anchorPos.x, anchorPos.y, DEFAULT_READABLE_ZOOM, animate, verticalOffset);
      }
      return true;
    },
    [panToModelCenter],
  );
  const focusCameraRef = useRef(focusCamera);
  focusCameraRef.current = focusCamera;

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
  const hasInitialRenderRef = useRef(false);
  const lastLayoutSigRef = useRef('');

  // 初始化 Cytoscape 实例 + 容器尺寸监听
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
      const inst = cyRef.current;
      if (!inst) return;
      inst.resize();
      const pendingReq = pendingFocusAfterRenderRef.current;
      if (pendingReq && inst.nodes().length > 0 && inst.width() > 0 && inst.height() > 0) {
        if (
          focusCameraRef.current(
            inst,
            pendingReq.type,
            pendingReq.nodeId,
            false,
            pendingReq.verticalOffset ?? 0,
          )
        ) {
          pendingFocusAfterRenderRef.current = null;
        }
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
      hasInitialRenderRef.current = false;
      lastLayoutSigRef.current = '';
    };
  }, []);

  // 同步图谱元素 + 零重叠 Neo4j 布局动画（仅在存在显式聚焦指令时移动镜头，审核刷新绝不跳镜头）
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;

    const nextNodeIds = new Set<string>();
    const nextEdgeIds = new Set<string>();
    for (const el of built.elements) {
      const id = String(el.data.id);
      if ('source' in el.data && 'target' in el.data) nextEdgeIds.add(id);
      else nextNodeIds.add(id);
    }

    if (nextNodeIds.size === 0) {
      cy.elements().remove();
      lastLayoutSigRef.current = '';
      return;
    }

    const prevCount = cy.nodes().length;
    const isInitial = prevCount === 0 || !hasInitialRenderRef.current;

    const layoutSig = [...nextNodeIds].sort().join('|');
    const topologyChanged = layoutSig !== lastLayoutSigRef.current;
    lastLayoutSigRef.current = layoutSig;

    const positions =
      isInitial || topologyChanged
        ? computeNeo4jLayout(built.layoutNodes, built.layoutEdges, pinnedPositionsRef.current)
        : null;

    const parentLookup = new Map<string, string>();
    for (const ln of built.layoutNodes) {
      if (ln.parentId) parentLookup.set(ln.id, ln.parentId);
    }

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

        if (existing.length > 0) {
          existing.data(el.data);
          existing.classes(el.classes || '');
        } else {
          const targetPos = positions?.get(id) || { x: 0, y: 0 };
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

    let focusTimer: number | null = null;
    let rafId: number | null = null;
    if (isInitial) {
      if (positions) {
        cy.nodes().forEach((n) => {
          const p = positions.get(n.id());
          if (p) n.position(p);
        });
      }
      hasInitialRenderRef.current = true;
      const initialReq = pendingFocusAfterRenderRef.current || {
        type: 'fit_readable' as const,
        verticalOffset: INITIAL_VERTICAL_OFFSET_PX,
      };
      pendingFocusAfterRenderRef.current = initialReq;

      // 首帧同步居中，消除任何左上角 (0,0) 闪现；若此时容器尚未完成 flex 排版，
      // 保留 pendingFocusAfterRenderRef 由下一帧 rAF 或 ResizeObserver 补齐居中。
      cy.resize();
      const initW = cy.width();
      const initH = cy.height();
      if (focusCamera(cy, initialReq.type, initialReq.nodeId, false, initialReq.verticalOffset ?? 0)) {
        pendingFocusAfterRenderRef.current = null;
      }
      rafId = window.requestAnimationFrame(() => {
        const inst = cyRef.current;
        if (!inst) return;
        inst.resize();
        const stillPending = pendingFocusAfterRenderRef.current;
        if (stillPending) {
          if (focusCamera(inst, stillPending.type, stillPending.nodeId, false, stillPending.verticalOffset ?? 0)) {
            pendingFocusAfterRenderRef.current = null;
          }
        } else if (inst.width() !== initW || inst.height() !== initH) {
          // 顶部胶囊条首帧换行导致画布高度变化时，静默校正居中
          focusCamera(inst, initialReq.type, initialReq.nodeId, false, initialReq.verticalOffset ?? 0);
        }
      });
    } else if (topologyChanged && positions) {
      cy.nodes().forEach((n) => {
        const p = positions.get(n.id());
        if (p) {
          n.stop(true, false);
          n.animate({ position: p }, { duration: 260, easing: 'ease-out-cubic' });
        }
      });
      if (pendingFocusAfterRenderRef.current) {
        focusTimer = window.setTimeout(() => {
          const inst = cyRef.current;
          const req = pendingFocusAfterRenderRef.current;
          if (!inst || !req) return;
          inst.resize();
          if (focusCamera(inst, req.type, req.nodeId, true, req.verticalOffset ?? 0)) {
            pendingFocusAfterRenderRef.current = null;
          }
        }, 280);
      }
    } else if (pendingFocusAfterRenderRef.current) {
      const req = pendingFocusAfterRenderRef.current;
      cy.resize();
      if (focusCamera(cy, req.type, req.nodeId, true, req.verticalOffset ?? 0)) {
        pendingFocusAfterRenderRef.current = null;
      }
    }

    return () => {
      if (focusTimer !== null) window.clearTimeout(focusTimer);
      if (rafId !== null) window.cancelAnimationFrame(rafId);
    };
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
      if (prev === next && (next === 'all' || next.startsWith('label:'))) {
        pendingFocusAfterRenderRef.current = {
          type: 'fit_readable',
          verticalOffset: INITIAL_VERTICAL_OFFSET_PX,
        };
        return 'curated';
      }
      pendingFocusAfterRenderRef.current = {
        type: next === 'all' ? 'root' : 'fit_readable',
        verticalOffset: next === 'curated' ? INITIAL_VERTICAL_OFFSET_PX : 0,
      };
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
    focusCamera(
      cy,
      scopeMode === 'all' ? 'root' : 'fit_readable',
      undefined,
      true,
      scopeMode === 'curated' ? INITIAL_VERTICAL_OFFSET_PX : 0,
    );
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
    pendingFocusAfterRenderRef.current = {
      type: scopeMode === 'all' ? 'root' : 'fit_readable',
      verticalOffset: scopeMode === 'curated' ? INITIAL_VERTICAL_OFFSET_PX : 0,
    };
    setExpandedNodes(new Set());
    setExpandedExternalNodes(new Set());
  }, [scopeMode]);

  const hasCuratedSplit = built.totalHop1Count > CURATED_TRIGGER_THRESHOLD && !onlyPending;

  return (
    <div className="pano-stage">
      {/* 完整展示全部节点类别胶囊（自动折行、绝不截断；大病种静默默认疏朗视图） */}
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

      {/* 纯净画布容器（右侧抽屉与缩放条均挂在此容器内，抽屉严格位于胶囊条下方、永不遮挡类别胶囊） */}
      <div className="pano-canvas-area">
        <div ref={containerRef} className="pano-cy-container" />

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

        {drawerSlot}
      </div>
    </div>
  );
}
