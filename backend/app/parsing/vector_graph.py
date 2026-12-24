"""Read direct edges only where PDF strokes form unambiguous rooted trees."""
from __future__ import annotations

from collections import defaultdict
from math import dist, hypot


def _projection(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    t = ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / (dx*dx+dy*dy)
    return t, dist(p, (a[0]+dx*t, a[1]+dy*t))


def arrow_head(items):
    """Return the point and base midpoint of a closed isosceles head."""
    if len(items) != 3 or any(i[0] not in ("l", "c") for i in items):
        return None
    if any(dist(edge[1], items[i-1][-1]) > .1 for i, edge in enumerate(items)):
        return None
    points = [tuple(item[1]) for item in items]
    candidates = []
    for i, p in enumerate(points):
        a, b = points[i-1], points[i-2]
        width = dist(a, b)
        middle = ((a[0]+b[0])/2, (a[1]+b[1])/2)
        if 1 < width <= 12 and .8*width < dist(middle, p) <= 14 and abs(dist(a, p)-dist(b, p)) < .2:
            candidates.append((p, middle))
    return candidates[0] if len(candidates) == 1 else None


def _hit(box, p, previous, tol):
    # The extension must meet the facing edge, not the side of a nearby box.
    dx, dy = p[0]-previous[0], p[1]-previous[1]
    size = hypot(dx, dy)
    for axis, delta in enumerate((dx, dy)):
        if not delta:
            continue
        t = (box[axis if delta > 0 else axis+2]-p[axis]) / delta
        other = p[1-axis] + (dy if axis == 0 else dx)*t
        # Diagonal heads can stop a couple of points short of a horizontal
        # edge. Require both the tip and its projection to face the box.
        gap = t * abs(delta)
        if (-.75 <= gap <= tol and t*size <= tol*5
                and box[1-axis] < other < box[3-axis]
                and box[1-axis] < p[1-axis] < box[3-axis]):
            return True
    return False


def _network(strokes, heads):
    """Snap arrow stems and split at T junctions. Reject crossings and overlaps."""
    if any(dist(*line) < 1 for line in strokes) or any(dist(*head) < 1 for head in heads):
        return
    lines = [list(line) for line in strokes]
    ends = {}
    for tip, middle in heads:
        matches = []
        for i, line in enumerate(lines):
            for j in (0, 1):
                p, back = line[j], line[1-j]
                t, error = _projection(p, middle, tip)
                if (-.1 <= t <= .9 and error < .32 and dist(back, tip) > dist(p, tip)
                        and _projection(tip, back, p)[1] < .45):
                    matches.append((i, j))
        if len(matches) != 1:
            return
        i, j = matches[0]
        if i in ends:
            return
        lines[i][j] = tip
        ends[i] = tip

    vertices = []
    for line in lines:
        for j, p in enumerate(line):
            near = [v for v in vertices if dist(v, p) < .45]
            if len(near) > 1:
                return
            if near:
                line[j] = near[0]
            else:
                vertices.append(p)
        if dist(*line) < 1:
            return
    graph, arrows = defaultdict(set), set()
    for i, (a, b) in enumerate(lines):
        cuts = [(0, a), (1, b)]
        for v in vertices:
            if v in (a, b):
                continue
            t, error = _projection(v, a, b)
            if 0 < t < 1 and error < .45:
                cuts.append((t, v))
        cuts.sort()
        for (_, u), (_, v) in zip(cuts, cuts[1:]):
            if v in graph[u] or dist(u, v) < 1:
                return
            graph[u].add(v)
            graph[v].add(u)
        if i in ends:
            if dist(ends[i], a) < .45:
                arrows.add((cuts[1][1], a))
            else:
                arrows.add((cuts[-2][1], b))
    if any(len(n) > 3 for n in graph.values()):
        return
    for i, (a, b) in enumerate(lines):
        for c, d in lines[:i]:
            if _crosses(a, b, c, d):
                return
    return graph, arrows


def _crosses(a, b, c, d):
    def signed(p, u, v):
        return ((p[0]-u[0])*(v[1]-u[1]) - (p[1]-u[1])*(v[0]-u[0]))/dist(u, v)
    def opposite(x, y):
        return x*y < 0 and min(abs(x), abs(y)) > .45
    return opposite(signed(a,c,d), signed(b,c,d)) and opposite(signed(c,a,b), signed(d,a,b))


def _through_box(a, b, box):
    """Intersect the segment parameter ranges inside each coordinate slab."""
    start, end = 0., 1.
    for i in (0, 1):
        low, high = box[i]+.8, box[i+2]-.8
        delta = b[i]-a[i]
        if not delta:
            if not low <= a[i] <= high:
                return False
        else:
            lo, hi = sorted(((low-a[i])/delta, (high-a[i])/delta))
            start, end = max(start, lo), min(end, hi)
    return start <= end


def trace_edges(nodes, strokes, heads):
    """Every shaft must be accounted for and each terminal must have a head."""
    if not heads or not strokes or len(nodes) > 150 or len(strokes) > 200 or len(heads) > len(strokes):
        return
    network = _network(strokes, heads)
    if not network:
        return
    graph, arrows = network
    # A connector must not pass through an intervening box. Shrink by
    # the snapping tolerance to allow a tip drawn just past the border.
    for p, neighbors in graph.items():
        for q in neighbors:
            if p < q and any(_through_box(p, q, node["bbox"]) for node in nodes):
                return
    tips = {end for _, end in arrows}
    ports = {}
    for p, neighbors in graph.items():
        if len(neighbors) != 1:
            continue
        hits = [i for i, node in enumerate(nodes)
                if _hit(node["bbox"], p, next(iter(neighbors)), 2.5 if p in tips else .7)]
        if len(hits) != 1:
            return
        ports[p] = hits[0]
    edges, seen = [], set()
    stack = [(i, [p]) for p, i in ports.items() if p not in tips]
    while stack:
        source, path = stack.pop()
        p = path[-1]
        if p in seen:
            return
        seen.add(p)
        if len(path) > 1 and p in ports:
            if source == ports[p] or (path[-2], p) not in arrows:
                return
            edges.append(dict(source=source, target=ports[p], path=[list(q) for q in path]))
        for v in sorted(graph[p]):
            if len(path) > 1 and v == path[-2]:
                continue
            if (v, p) in arrows:
                return
            stack.append((source, path+[v]))
    if len(seen) != len(graph) or len({(e["source"], e["target"]) for e in edges}) != len(edges):
        return
    # A disconnected group of boxes can be a legend or a second figure.
    connected = {0}
    while True:
        more = {e["target"] for e in edges if e["source"] in connected} | {
            e["source"] for e in edges if e["target"] in connected}
        if more <= connected:
            break
        connected.update(more)
    if len(connected) == len(nodes):
        return sorted(edges, key=lambda e: (e["source"], e["target"]))


def bind_labels(page, area, nodes, edges):
    """Require a unique adjacent branch for each label between the boxes."""
    import fitz

    boxes = [fitz.Rect(n["bbox"]) for n in nodes]
    interior = fitz.Rect(area.x0, min(b.y0 for b in boxes), area.x1, max(b.y1 for b in boxes))
    assigned = defaultdict(list)
    for block in page.get_text("dict", clip=interior, flags=0)["blocks"]:
        for line in block.get("lines", []):
            rect = fitz.Rect(line["bbox"])
            center = (rect.tl+rect.br)*.5
            if any(box.contains(center) for box in boxes):
                continue
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            matches = set()
            for i, edge in enumerate(edges):
                for a, b in zip(edge["path"], edge["path"][1:]):
                    t, error = _projection(center, a, b)
                    if 0 < t < 1 and error < min(12, rect.height*1.1):
                        matches.add(i)
            if len(matches) != 1:
                return False
            assigned[matches.pop()].append((rect.y0, rect.x0, text, list(rect)))
    for i, pieces in assigned.items():
        pieces.sort()
        def _aligned(a, b):
            if abs(a[1] - b[1]) <= 1.5:
                return True
            ca = (a[3][0] + a[3][2]) / 2
            cb = (b[3][0] + b[3][2]) / 2
            return abs(ca - cb) <= 2.5
        if any(not _aligned(x, y) or y[0]-x[0] > 1.5*(x[3][3]-x[0])
               for x, y in zip(pieces, pieces[1:])):
            return False
        edges[i].update(label="".join(p[2] for p in pieces), label_boxes=[p[3] for p in pieces])
    return True
