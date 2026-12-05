/**
 * 纯 Neo4j 风格自由网络图空间布局引擎（Apple / Google 大留白疏朗版）：
 * - 零假聚合盒子：直接为真实节点分配通透的同心星环与卫星展开位置
 * - 疏密自适应：<=30 节点采用宽敞双环高留白（默认精选 24 节点 & 单类筛选）；全量 160+ 节点同样保留舒适间距
 * - 确定性圆斥力松弛：保证任意多跳展开严格零重叠
 */

export interface LayoutNodeInput {
  id: string;
  radius: number;
  depth: number;
  group: string;
  isRoot: boolean;
  childCount: number;
  hasIssue: boolean;
  parentId?: string;
}

export interface LayoutEdgeInput {
  source: string;
  target: string;
}

export interface Point2D {
  x: number;
  y: number;
}

const GROUP_ORDER: Record<string, number> = {
  plan: 1,
  basis: 2,
  drug: 3,
  treatment_op: 4,
  exam_image: 5,
  symptom: 6,
  complication: 7,
  guide_other: 8,
};

export function computeNeo4jLayout(
  nodes: LayoutNodeInput[],
  edges: LayoutEdgeInput[],
  pinnedPositions?: Map<string, Point2D>,
): Map<string, Point2D> {
  const pos = new Map<string, Point2D>();
  if (nodes.length === 0) return pos;

  const nodeMap = new Map<string, LayoutNodeInput>();
  for (const n of nodes) nodeMap.set(n.id, n);

  const roots = nodes.filter((n) => n.isRoot);
  const rootSet = new Set(roots.map((r) => r.id));

  // 1. 放置根病种节点
  const rootAnchors = new Map<string, Point2D>();
  if (roots.length === 1) {
    const p = pinnedPositions?.get(roots[0].id) || { x: 0, y: 0 };
    pos.set(roots[0].id, { ...p });
    rootAnchors.set(roots[0].id, { ...p });
  } else if (roots.length > 1) {
    const spacing = 780;
    const startX = -((roots.length - 1) * spacing) / 2;
    roots.forEach((r, idx) => {
      const p = pinnedPositions?.get(r.id) || { x: startX + idx * spacing, y: 0 };
      pos.set(r.id, { ...p });
      rootAnchors.set(r.id, { ...p });
    });
  }

  const primaryRootPos = roots.length > 0 ? pos.get(roots[0].id)! : { x: 0, y: 0 };
  const hop1Nodes: LayoutNodeInput[] = [];
  const deepNodes: LayoutNodeInput[] = [];

  for (const n of nodes) {
    if (n.isRoot) continue;
    if (n.depth <= 1 || !n.parentId || rootSet.has(n.parentId)) {
      hop1Nodes.push(n);
    } else {
      deepNodes.push(n);
    }
  }

  // 根据规模动态控制舒适留白（小图/精选图极度疏朗，全量大图也拉松避免压抑）
  const isAiryScale = hop1Nodes.length <= 32;
  const nodeGap = isAiryScale ? 42 : 36;

  // 2. 排布 1-hop 真实节点
  const idealPos = new Map<string, Point2D>();
  for (const r of roots) {
    idealPos.set(r.id, { ...pos.get(r.id)! });
  }

  if (hop1Nodes.length > 0) {
    const byGroup = new Map<string, LayoutNodeInput[]>();
    for (const n of hop1Nodes) {
      const arr = byGroup.get(n.group) || [];
      arr.push(n);
      byGroup.set(n.group, arr);
    }

    const sortedGroups = [...byGroup.entries()].sort(
      ([ga], [gb]) => (GROUP_ORDER[ga] ?? 99) - (GROUP_ORDER[gb] ?? 99),
    );

    for (const [, list] of sortedGroups) {
      list.sort((a, b) => {
        if ((a.childCount > 0 ? 0 : 1) !== (b.childCount > 0 ? 0 : 1)) {
          return a.childCount > 0 ? -1 : 1;
        }
        if (b.childCount !== a.childCount) return b.childCount - a.childCount;
        if ((a.hasIssue ? 0 : 1) !== (b.hasIssue ? 0 : 1)) {
          return a.hasIssue ? -1 : 1;
        }
        return a.id.localeCompare(b.id);
      });
    }

    const totalHop1 = hop1Nodes.length;

    if (totalHop1 <= 10) {
      // 极简星环（例如治疗方案 4、药品 7、症状 10）：大留白经典单环
      const radius = Math.max(198, Math.min(265, 162 + totalHop1 * 12));
      const flat = sortedGroups.flatMap(([, list]) => list);
      const startAngle = -Math.PI / 2;
      flat.forEach((n, idx) => {
        const angle = startAngle + (idx / flat.length) * Math.PI * 2;
        const pt = {
          x: primaryRootPos.x + Math.cos(angle) * radius,
          y: primaryRootPos.y + Math.sin(angle) * radius,
        };
        idealPos.set(n.id, pt);
        pos.set(n.id, pinnedPositions?.get(n.id) ? { ...pinnedPositions.get(n.id)! } : { ...pt });
      });
    } else if (totalHop1 <= 30) {
      // 疏朗双环（默认「精选 24」及中等单类如 并发症 21、检查方案 22）：
      // 内环放 8~10 个核心/枢纽节点，外环放其余节点，四周留足空白与边文字走廊
      const flat = sortedGroups.flatMap(([, list]) => list);
      const innerCount = Math.min(10, Math.max(7, Math.round(totalHop1 * 0.36)));
      // 按临床重要度把枢纽放内环，其余均匀散在外环并保持色相顺滑相连
      const prioritized = [...flat].sort((a, b) => {
        if ((a.childCount > 0 ? 0 : 1) !== (b.childCount > 0 ? 0 : 1)) {
          return a.childCount > 0 ? -1 : 1;
        }
        return (GROUP_ORDER[a.group] ?? 99) - (GROUP_ORDER[b.group] ?? 99);
      });
      const innerSet = new Set(prioritized.slice(0, innerCount).map((n) => n.id));
      const innerRing = flat.filter((n) => innerSet.has(n.id));
      const outerRing = flat.filter((n) => !innerSet.has(n.id));

      const rInner = 196;
      const rOuter = 342;
      const startAngle = -Math.PI / 2;

      innerRing.forEach((n, idx) => {
        const angle = startAngle + (idx / innerRing.length) * Math.PI * 2;
        const pt = {
          x: primaryRootPos.x + Math.cos(angle) * rInner,
          y: primaryRootPos.y + Math.sin(angle) * rInner,
        };
        idealPos.set(n.id, pt);
        pos.set(n.id, pinnedPositions?.get(n.id) ? { ...pinnedPositions.get(n.id)! } : { ...pt });
      });

      const outerOffset = Math.PI / Math.max(1, outerRing.length);
      outerRing.forEach((n, idx) => {
        const angle = startAngle + outerOffset + (idx / outerRing.length) * Math.PI * 2;
        const pt = {
          x: primaryRootPos.x + Math.cos(angle) * rOuter,
          y: primaryRootPos.y + Math.sin(angle) * rOuter,
        };
        idealPos.set(n.id, pt);
        pos.set(n.id, pinnedPositions?.get(n.id) ? { ...pinnedPositions.get(n.id)! } : { ...pt });
      });
    } else {
      // 全量展开模式（>30 节点）：加大环距与弧距，摆脱蜂窝压迫感
      const groupCount = sortedGroups.length;
      const sectorGap = groupCount > 1 ? 0.065 : 0;
      const usableAngle = Math.PI * 2 - sectorGap * groupCount;
      const weights = sortedGroups.map(([, list]) => Math.max(2.4, list.length));
      const totalWeight = weights.reduce((acc, w) => acc + w, 0);

      let cursorAngle = -Math.PI / 2;
      const baseRadius = 196;
      const ringStep = 128;
      const nodePitch = 116;

      sortedGroups.forEach(([, list], gIdx) => {
        const span = (weights[gIdx] / totalWeight) * usableAngle;
        const sectorStart = cursorAngle;
        cursorAngle += span + sectorGap;

        let placed = 0;
        let ringIdx = 0;
        while (placed < list.length) {
          const R = baseRadius + ringIdx * ringStep;
          const arcLen = Math.max(nodePitch, span * R);
          const cap = Math.max(1, Math.floor(arcLen / nodePitch));
          const countInRing = Math.min(cap, list.length - placed);

          for (let i = 0; i < countInRing; i += 1) {
            const n = list[placed + i];
            const frac =
              countInRing === 1
                ? 0.5
                : (i + 0.5 + (ringIdx % 2 === 1 && countInRing < cap ? 0.16 : 0)) / countInRing;
            const clampedFrac = Math.min(0.95, Math.max(0.05, frac));
            const angle = sectorStart + clampedFrac * span;
            const pt = {
              x: primaryRootPos.x + Math.cos(angle) * R,
              y: primaryRootPos.y + Math.sin(angle) * R,
            };
            idealPos.set(n.id, pt);
            pos.set(n.id, pinnedPositions?.get(n.id) ? { ...pinnedPositions.get(n.id)! } : { ...pt });
          }

          placed += countInRing;
          ringIdx += 1;
        }
      });
    }
  }

  // 3. 放置已展开的 2~4 跳子节点（加宽卫星扇半径，避免边文字拥挤）
  deepNodes.sort((a, b) => a.depth - b.depth);
  const childrenByParent = new Map<string, LayoutNodeInput[]>();
  for (const n of deepNodes) {
    const pid = n.parentId || roots[0]?.id || '';
    const arr = childrenByParent.get(pid) || [];
    arr.push(n);
    childrenByParent.set(pid, arr);
  }

  for (const [pid, children] of childrenByParent.entries()) {
    const pPos = pos.get(pid) || primaryRootPos;
    const dx = pPos.x - primaryRootPos.x;
    const dy = pPos.y - primaryRootPos.y;
    const baseAngle = Math.hypot(dx, dy) > 1 ? Math.atan2(dy, dx) : 0;

    let placed = 0;
    let subRing = 0;
    while (placed < children.length) {
      const subR = 156 + subRing * 106;
      const spread =
        children.length <= 4
          ? Math.min(Math.PI * 0.85, Math.max(0.6, (children.length - 1) * 0.48))
          : Math.PI * 1.25;
      const cap = Math.max(1, Math.floor((spread * subR) / 96));
      const count = Math.min(cap, children.length - placed);

      for (let i = 0; i < count; i += 1) {
        const ch = children[placed + i];
        const offset = count === 1 ? 0 : ((i / (count - 1)) - 0.5) * spread;
        const angle = baseAngle + offset;
        const pt = {
          x: pPos.x + Math.cos(angle) * subR,
          y: pPos.y + Math.sin(angle) * subR,
        };
        idealPos.set(ch.id, pt);
        pos.set(ch.id, pinnedPositions?.get(ch.id) ? { ...pinnedPositions.get(ch.id)! } : { ...pt });
      }
      placed += count;
      subRing += 1;
    }
  }

  // 4. 轻量级确定性圆斥力松弛 + 父子弹性归拢
  const pinnedSet = new Set<string>([...rootSet, ...(pinnedPositions ? pinnedPositions.keys() : [])]);
  const nodeList = nodes;
  const nLen = nodeList.length;

  const deepParentLinks: { parent: string; child: string; idealDist: number }[] = [];
  for (const n of deepNodes) {
    if (n.parentId && pos.has(n.parentId) && pos.has(n.id)) {
      const pNode = nodeMap.get(n.parentId);
      deepParentLinks.push({
        parent: n.parentId,
        child: n.id,
        idealDist: (pNode?.radius || 36) + n.radius + 84,
      });
    }
  }

  const sharedCrossLinks =
    roots.length > 1
      ? edges.filter((e) => rootSet.has(e.source) || rootSet.has(e.target))
      : [];

  const relaxIters = deepNodes.length > 0 || roots.length > 1 ? 56 : 22;

  for (let iter = 0; iter < relaxIters; iter += 1) {
    for (let i = 0; i < nLen; i += 1) {
      const ni = nodeList[i];
      const pi = pos.get(ni.id)!;
      for (let j = i + 1; j < nLen; j += 1) {
        const nj = nodeList[j];
        const pj = pos.get(nj.id)!;

        let dx = pj.x - pi.x;
        let dy = pj.y - pi.y;
        let dist = Math.hypot(dx, dy);
        const minDist = ni.radius + nj.radius + nodeGap;

        if (dist < minDist) {
          if (dist < 0.01) {
            const fallbackAngle = ((i * 31 + j * 17) % 360) * (Math.PI / 180);
            dx = Math.cos(fallbackAngle);
            dy = Math.sin(fallbackAngle);
            dist = 1;
          }
          const overlap = minDist - dist;
          const ux = dx / dist;
          const uy = dy / dist;

          const iFixed = pinnedSet.has(ni.id);
          const jFixed = pinnedSet.has(nj.id);

          if (iFixed && jFixed) continue;
          if (iFixed) {
            pj.x += ux * overlap * 0.85;
            pj.y += uy * overlap * 0.85;
          } else if (jFixed) {
            pi.x -= ux * overlap * 0.85;
            pi.y -= uy * overlap * 0.85;
          } else {
            const wi = ni.depth < nj.depth ? 0.36 : ni.depth > nj.depth ? 0.64 : 0.5;
            const wj = 1 - wi;
            pi.x -= ux * overlap * wi * 0.72;
            pi.y -= uy * overlap * wi * 0.72;
            pj.x += ux * overlap * wj * 0.72;
            pj.y += uy * overlap * wj * 0.72;
          }
        }
      }
    }

    for (const link of deepParentLinks) {
      if (pinnedSet.has(link.child)) continue;
      const pp = pos.get(link.parent)!;
      const cp = pos.get(link.child)!;
      const dx = cp.x - pp.x;
      const dy = cp.y - pp.y;
      const dist = Math.hypot(dx, dy);
      if (dist > link.idealDist + 32) {
        const pull = (dist - (link.idealDist + 32)) * 0.14;
        cp.x -= (dx / dist) * pull;
        cp.y -= (dy / dist) * pull;
      }
    }

    if (iter < relaxIters - 15) {
      for (const n of hop1Nodes) {
        if (pinnedSet.has(n.id)) continue;
        const cur = pos.get(n.id)!;
        const target = idealPos.get(n.id);
        if (!target) continue;
        cur.x += (target.x - cur.x) * 0.04;
        cur.y += (target.y - cur.y) * 0.04;
      }
    }

    if (sharedCrossLinks.length > 0 && iter < 25) {
      for (const e of sharedCrossLinks) {
        const isSrcRoot = rootSet.has(e.source);
        const rootId = isSrcRoot ? e.source : e.target;
        const otherId = isSrcRoot ? e.target : e.source;
        if (pinnedSet.has(otherId)) continue;
        const rp = rootAnchors.get(rootId);
        const op = pos.get(otherId);
        if (!rp || !op) continue;
        const dx = op.x - rp.x;
        const dy = op.y - rp.y;
        const dist = Math.hypot(dx, dy);
        if (dist > 360) {
          op.x -= (dx / dist) * 6;
          op.y -= (dy / dist) * 6;
        }
      }
    }
  }

  // 5. 最终严格无重叠收尾迭代
  for (let pass = 0; pass < 26; pass += 1) {
    let anyOverlap = false;
    for (let i = 0; i < nLen; i += 1) {
      const ni = nodeList[i];
      const pi = pos.get(ni.id)!;
      for (let j = i + 1; j < nLen; j += 1) {
        const nj = nodeList[j];
        const pj = pos.get(nj.id)!;
        let dx = pj.x - pi.x;
        let dy = pj.y - pi.y;
        let dist = Math.hypot(dx, dy);
        const minDist = ni.radius + nj.radius + nodeGap;
        if (dist < minDist - 0.5) {
          anyOverlap = true;
          if (dist < 0.01) {
            dx = 1;
            dy = 0;
            dist = 1;
          }
          const push = (minDist - dist) * 0.52;
          const ux = dx / dist;
          const uy = dy / dist;
          const iFixed = pinnedSet.has(ni.id);
          const jFixed = pinnedSet.has(nj.id);
          if (!iFixed && !jFixed) {
            pi.x -= ux * push;
            pi.y -= uy * push;
            pj.x += ux * push;
            pj.y += uy * push;
          } else if (iFixed && !jFixed) {
            pj.x += ux * push * 2;
            pj.y += uy * push * 2;
          } else if (!iFixed && jFixed) {
            pi.x -= ux * push * 2;
            pi.y -= uy * push * 2;
          }
        }
      }
    }
    if (!anyOverlap) break;
  }

  return pos;
}
