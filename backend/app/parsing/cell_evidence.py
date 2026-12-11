"""Cross-check single-line numeric cells against native PDF word positions."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re


def _key(value):
    return "".join(str(value).split())


@dataclass
class Cell:
    text: str
    bbox: list[float]


def _cell(words):
    return Cell(" ".join(w[4] for w in words), [
        min(w[0] for w in words), min(w[1] for w in words),
        max(w[2] for w in words), max(w[3] for w in words),
    ])


def _visual_lines(words):
    lines = []
    line_centers = []
    line_heights = []
    for word in sorted(words, key=lambda w: (w[1] + w[3], w[0])):
        center = (word[1] + word[3]) / 2
        word_h = max(0.5, word[3] - word[1])
        if lines:
            baseline = sum(line_centers[-1]) / len(line_centers[-1])
            ref_h = max(line_heights[-1])
            tol = max(min(word_h, ref_h) * 0.28, min(max(word_h, ref_h) * 0.22, 2.5))
            if abs(center - baseline) <= tol:
                lines[-1].append(word)
                line_centers[-1].append(center)
                line_heights[-1].append(word_h)
                continue
        lines.append([word])
        line_centers.append([center])
        line_heights.append([word_h])
    return [sorted(line, key=lambda w: w[0]) for line in lines]


def _header_spans(line, headers):
    """All headers must match, in order, on one physical line."""
    spans = []
    offset = 0
    for header in headers:
        start = offset
        text = ""
        while offset < len(line) and len(text) < len(header):
            text += _key(line[offset][4])
            offset += 1
        if not header or text != header:
            return None
        spans.append((line[start][0], line[offset - 1][2]))
    return spans if offset == len(line) else None


def _header_centers(line, headers):
    spans = _header_spans(line, headers)
    return [(left + right) / 2 for left, right in spans] if spans is not None else None


def _column_boundaries(spans, data_lines):
    """Locate column cut x-coordinates using clear vertical gutters when present."""
    boundaries = []
    for (l0, r0), (l1, r1) in zip(spans, spans[1:]):
        c0, c1 = (l0 + r0) / 2, (l1 + r1) / 2
        lo, hi = (r0, l1) if r0 < l1 else (c0, c1)
        if hi <= lo:
            boundaries.append((c0 + c1) / 2)
            continue
        occupied = []
        for line in data_lines:
            for w in line:
                wx0, wx1 = w[0], w[2]
                # Ignore full-width spanning lines (e.g. merged banners/footnotes).
                if wx0 < c0 and wx1 > c1:
                    continue
                if wx1 > lo and wx0 < hi:
                    occupied.append((max(lo, wx0), min(hi, wx1)))
        occupied.sort()
        merged = []
        for a, b in occupied:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        gaps = []
        cursor = lo
        for a, b in merged:
            if a > cursor:
                gaps.append((cursor, a))
            cursor = max(cursor, b)
        if hi > cursor:
            gaps.append((cursor, hi))
        if gaps:
            best = max(gaps, key=lambda g: g[1] - g[0])
            boundaries.append((best[0] + best[1]) / 2)
        else:
            boundaries.append((lo + hi) / 2)
    return boundaries


def _column_cells(line, edges):
    cells = []
    for left, right in zip(edges, edges[1:]):
        inside = [w for w in line if w[0] < right and w[2] > left]
        if inside and all(left <= w[0] and w[2] <= right for w in inside):
            cells.append(_cell(inside))
        else:
            cells.append(None)
    return cells


def _numeric(text):
    return re.fullmatch(r"[<>≤≥±+−-]?\s*\d[\d.,\s]*(?:[a-zA-Zµμ%°/]+)?", text.strip()) is not None


def _value_key(text):
    # Whitespace before a unit is cosmetic. A space between digits can
    # separate two distinct identifiers and must survive comparison.
    return re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", " ".join(str(text).split()))


def _aligned_neighbor(other, expected, cell):
    if other is None or _value_key(other.text) != _value_key(expected):
        return False
    same_pattern = re.sub(r"\d", "#", other.text) == re.sub(r"\d", "#", cell.text)
    return same_pattern and max(abs(other.bbox[k] - cell.bbox[k]) for k in (0, 2)) <= 3


def reconcile_numeric_cells(rows, words, page_no):
    """Use unique row labels and a complete header. Fill only bracketed aligned blanks."""
    if len(rows) < 2 or len(rows[0]) < 2 or any(len(row) != len(rows[0]) for row in rows):
        return [], []
    headers = [_key(v) for v in rows[0]]
    lines = _visual_lines(words)
    matches = [(i, spans) for i, line in enumerate(lines)
               if (spans := _header_spans(line, headers))]
    if len(matches) != 1:
        return [], []
    header_index, spans = matches[0]
    data_lines = lines[header_index + 1:]
    boundaries = _column_boundaries(spans, data_lines)
    edges = [float("-inf"), *boundaries, float("inf")]
    physical = [_column_cells(line, edges) for line in data_lines]
    labels = defaultdict(list)
    for ri, row in enumerate(rows[1:], 1):
        for col, value in enumerate(row):
            if re.search(r"[^\W\d_]", str(value)) and not _numeric(str(value)):
                labels[col, _key(value)].append(ri)
    occurrences = Counter((col, _key(c.text)) for line in physical
                          for col, c in enumerate(line) if c)
    located = {}
    for index, line in enumerate(physical):
        anchors = set()
        for col, cell in enumerate(line):
            if cell:
                key = col, _key(cell.text)
                if len(labels[key]) == 1 and occurrences[key] == 1:
                    anchors.add(labels[key][0])
        if len(anchors) == 1:
            located[index] = anchors.pop()
    counts = Counter(located.values())
    located = {i: r for i, r in located.items() if counts[r] == 1}
    repairs, conflicts = [], []
    for index, ri in located.items():
        for col, cell in enumerate(physical[index]):
            if not cell or not _numeric(cell.text):
                continue
            value = str(rows[ri][col])
            if _value_key(value) == _value_key(cell.text):
                continue
            evidence = dict(row=ri, column=col, source=cell.text, previous=value,
                            page_no=page_no, bbox=cell.bbox)
            # Restrict automatic fills to the same numeric pattern and horizontal
            # extent as independently anchored cells immediately above and below.
            if not value.strip() and all(
                located.get(index + delta) == ri + delta
                and _aligned_neighbor(physical[index + delta][col], rows[ri + delta][col], cell)
                for delta in (-1, 1)
            ):
                repairs.append(evidence)
            else:
                conflicts.append(evidence)
    for evidence in repairs:
        rows[evidence["row"]][evidence["column"]] = evidence["source"]
    return repairs, conflicts

def matches_native_grid(rows, tokens):
    """Prove a rectangular, single-line-per-row table against positioned native tokens."""
    if len(rows) < 2 or len(rows[0]) < 2 or not tokens:
        return False
    width = len(rows[0])
    if any(len(row) != width or not all(str(cell).strip() for cell in row) for row in rows[1:]):
        return False
    # A headerless connective column carries its own literal operator.
    for col, label in enumerate(rows[0]):
        if not str(label).strip() and any(row[col] not in ("和", "或", "和/或", "and", "or") for row in rows[1:]):
            return False
    words = [(float(box[0][0]), float(box[0][1]), float(box[2][0]), float(box[2][1]), text)
             for box, text, _ in tokens]
    lines = _visual_lines(words)
    if len(lines) != len(rows):
        return False
    # Every source token must occur in one cell, on its original visual row.
    columns = [[] for _ in range(width)]
    for line, row in zip(lines, rows):
        index = 0
        for col, cell in enumerate(row):
            expected = _value_key(cell)
            if not expected:
                continue
            start = index
            while index < len(line):
                index += 1
                text = _value_key(" ".join(word[4] for word in line[start:index]))
                if text == expected:
                    break
                if not expected.startswith(text):
                    return False
            else:
                return False
            columns[col].append((line[start][0], line[index - 1][2]))
        if index != len(line):
            return False
    # A single vertical cut must separate adjacent columns on every row.
    return all(max(right for _, right in left) < min(x for x, _ in right_column)
               for left, right_column in zip(columns, columns[1:]))
