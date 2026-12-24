"""Cross-check single-line numeric cells against native PDF word positions."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_ROMAN_CLASS_MAP = {
    "I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ", "V": "Ⅴ",
    "VI": "Ⅵ", "VII": "Ⅶ", "VIII": "Ⅷ", "IX": "Ⅸ", "X": "Ⅹ",
}
_ROMAN_CLASS_RE = re.compile(r"(?<![A-Za-z])([IVX](?:\s*[IVX]){0,3})\s*类")
_MATH_AMBIGUOUS_RE = re.compile(r"[×=^∑∫]")


def _key(value):
    return "".join(str(value).split())


def _canonical_cell_key(value):
    text = str(value or "").translate(_FULLWIDTH_DIGITS).replace("µ", "μ").replace("−", "-")
    text = _ROMAN_CLASS_RE.sub(
        lambda m: (_ROMAN_CLASS_MAP[r] + "类") if (r := re.sub(r"\s+", "", m.group(1))) in _ROMAN_CLASS_MAP else m.group(0),
        text,
    )
    return re.sub(r"\s+", "", text).lower()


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

def positioned_words(tokens, offset=(0.0, 0.0)):
    """Convert corrected native span tokens to absolute PDF word coordinates."""
    dx, dy = offset
    return [(float(box[0][0]) + dx, float(box[0][1]) + dy,
             float(box[2][0]) + dx, float(box[2][1]) + dy, text)
            for box, text, _ in tokens or []]


def _stacked_header_grid(rows, lines, page_no):
    """Verify headers split over 2-3 baselines (e.g. a label above its unit).

    Every source word must match a cell in order. Use the physical overlap of
    adjacent spans to rejoin split decimals, never glue two stand-alone IDs.
    """
    if len(rows) < 3 or not rows[0] or len(rows[0]) < 2:
        return None
    width = len(rows[0])
    depth = len(lines) - len(rows) + 1
    if depth not in (2, 3) or any(len(row) != width for row in rows):
        return None
    if any(not _key(c) for c in rows[0]) or len({_key(row[0]) for row in rows[1:]}) != len(rows) - 1:
        return None
    bands = []
    for word in sorted((w for line in lines[:depth] for w in line), key=lambda w: w[0]):
        if not bands or word[0] >= bands[-1][1]:
            bands.append([word[0], word[2]])
        else:
            bands[-1][1] = max(bands[-1][1], word[2])
    if len(bands) != width:
        return None
    headers = ["".join(w[4] for line in lines[:depth] for w in line if left <= w[0] < right)
               for left, right in bands]
    if list(map(_key, headers)) != list(map(_key, rows[0])):
        return None

    # A common cut must separate columns across *all* data rows, and
    # each header's midpoint must be on the correct side of that cut.
    centers = [(left + right) / 2 for left, right in bands]
    left_limits, right_limits = centers[:-1], centers[1:]
    candidate, evidence = [list(rows[0])], []
    for ri, line in enumerate(lines[depth:], 1):
        offset, values = 0, []
        for col, expected in enumerate(rows[ri]):
            start = offset
            value = ""
            while offset < len(line):
                word = line[offset]
                if offset > start:
                    decimal = (re.search(r"\d\.$", value) and re.match(r"\d", word[4])
                               and word[0] <= line[offset - 1][2])
                    if not decimal:
                        value += " "
                value += word[4]
                offset += 1
                if _value_key(value) == _value_key(expected) or (
                    col and not _key(expected) and value in ("-", "—", "–")
                ):
                    break
                if not _value_key(expected).startswith(_value_key(value)):
                    return None
            else:
                return None
            box = _cell(line[start:offset]).bbox
            if col:
                right_limits[col - 1] = min(right_limits[col - 1], box[0])
            if col < width - 1:
                left_limits[col] = max(left_limits[col], box[2])
            values.append(value)
            evidence.append(dict(row=ri, column=col, text=value, page_no=page_no, bbox=box))
        if offset != len(line):
            return None
        candidate.append(values)
    if any(lo >= hi for lo, hi in zip(left_limits, right_limits)):
        return None
    return {"method": "native_stacked_header", "table": candidate, "cells": evidence,
            "column_boundaries": [(lo + hi) / 2 for lo, hi in zip(left_limits, right_limits)],
            "source_text": "\n".join(headers + [cell["text"] for cell in evidence])}


def recover_native_matrix(block, tokens, page_no, offset):
    """Rebuild unwrapped rows only when headers and row anchors determine the grid."""
    rows = block.get("table") or []
    lines = _visual_lines(positioned_words(tokens, offset))
    if len(lines) < 3:
        return None
    flat = len(rows) == 1 and len(rows[0]) == 1
    matches = []
    if flat:
        # A Boolean matrix has a descriptive left column and explicit marks
        # in the remaining columns. Empty positions are preserved as blanks.
        for index, line in enumerate(lines[:3]):
            if 2 <= len(line) <= 8 and all(re.search(r"[^\W\d_]", word[4]) and not _numeric(word[4]) for word in line):
                matches.append((index, [word[4] for word in line],
                                [(word[0], word[2]) for word in line], None))
    else:
        for header_index, header in enumerate(rows[:3]):
            if len(header) < 2 or not all(str(cell).strip() and not _numeric(str(cell)) for cell in header):
                continue
            headers = [_key(cell) for cell in header]
            for index, line in enumerate(lines[:4]):
                spans = _header_spans(line, headers)
                if spans is not None:
                    # Caption-only rows sometimes precede the real header.
                    preceding = rows[:header_index]
                    caption = _key(block.get("text") or "")
                    if all(all(not str(cell).strip() or _key(cell) in caption for cell in row)
                           for row in preceding):
                        matches.append((index, list(header), spans, rows[header_index + 1:]))
    if len(matches) != 1:
        return _stacked_header_grid(rows, lines, page_no) if not matches else None
    index, header, spans, expected = matches[0]
    caption = _key(block.get("text") or "")
    if any(not caption or _key("".join(word[4] for word in line)) not in caption
           for line in lines[:index]):
        return None
    body = lines[index + 1:]
    footnote = _key((block.get("metadata") or {}).get("table_footnote") or "")
    footer_start = next((i for i,line in enumerate(body)
                         if _key("".join(w[4] for w in line)).startswith(("注：", "注:", "Note:"))), None)
    if footer_start is not None:
        if not footnote or _key("".join(w[4] for line in body[footer_start:] for w in line)) != footnote:
            return None
        body = body[:footer_start]
    if expected is not None and len(body) != len(expected):
        return None
    boundaries = _column_boundaries(spans, body)
    edges = [float("-inf"), *boundaries, float("inf")]
    candidate = [header]
    evidence = []
    for ri, line in enumerate(body, 1):
        # A source fragment crossing a proposed column cut makes it ambiguous.
        if any(any(word[0] < edge < word[2] for edge in boundaries) for word in line):
            return None
        cells = _column_cells(line, edges)
        values = [cell.text if cell else "" for cell in cells]
        if not values[0]:
            return None
        if expected is None:
            if not any(values[1:]) or any(value not in ("", "√", "✓", "✔", "×", "+", "-", "—") for value in values[1:]):
                return None
        elif len(expected[ri - 1]) != len(header) or _key(values[0]) != _key(expected[ri - 1][0]):
            return None
        candidate.append(values)
        evidence.extend({"row":ri, "column":col, "text":cell.text,
                         "bbox":cell.bbox, "page_no":page_no}
                        for col, cell in enumerate(cells) if cell)
    labels = [_key(row[0]) for row in candidate[1:]]
    if len(labels) != len(set(labels)):
        return None
    return {"table":candidate, "cells":evidence, "column_boundaries":boundaries,
            "method":"native_boolean_grid" if flat else "native_anchored_rows"}

def _native_cell_text(chars):
    """Join original glyphs by baseline, keeping source spaces and line breaks."""
    bands = []
    for item in sorted(chars, key=lambda item: (item[0], item[1])):
        if not bands or item[0] - bands[-1][0][0] > 2.5:
            bands.append([])
        bands[-1].append(item)
    return "\n".join("".join(item[2] for item in sorted(band, key=lambda item:item[1])).strip()
                     for band in bands).strip()


def _match_row_labels(rows, labels):
    """Check the source row identities, permitting a merged label followed by empty slots."""
    actual = [_key(label) for _, label in labels]
    if not actual or len(set(actual)) != len(actual):
        return False
    expected = [_key(row[0]) for row in rows]
    if actual == [label for label in expected if label]:
        return True
    # Never repartition arbitrary text. Each merged cell must cover exactly its
    # own row and the adjacent empty slots. The next anchor must still line up.
    if len(actual) != len(expected) or len(actual) < 3:
        return False
    start = 0
    unchanged = 0
    for end in range(1, len(expected) + 1):
        if end < len(expected) and not expected[end]:
            continue
        if expected[start] != "".join(actual[start:end]):
            return False
        unchanged += end == start + 1
        start = end
    return unchanged >= 2


def recover_wrapped_matrix(block, page, region, tokens):
    """Recover multiline cells with exact source headers and the existing row-label sequence."""
    rows = block.get("table") or []
    # Formula layout and superscripts require a mathematical layout parser.
    # Never linearize them into an authoritative value by baseline sorting.
    if any(re.search(r"[×=^∑∫]", str(cell)) for row in rows for cell in row):
        return None
    if len(rows) < 3 or len(rows[0]) < 2 or not all(str(cell).strip() for cell in rows[0]):
        return None
    if not str(rows[1][0]).strip() or any(len(row) != len(rows[0]) for row in rows[1:]):
        return None
    words = positioned_words(tokens, (region.x0, region.y0))
    lines = _visual_lines(words)
    headers = [_key(cell) for cell in rows[0]]
    matches = [(i, spans) for i,line in enumerate(lines[:4]) if (spans:=_header_spans(line,headers))]
    if len(matches) != 1:
        return None
    header_index, spans = matches[0]
    caption = _key(block.get("text") or "")
    if any(_key("".join(w[4] for w in line)) not in caption for line in lines[:header_index]):
        return None
    body = lines[header_index+1:]
    boundaries = _column_boundaries(spans,body)
    labels = []
    for index,line in enumerate(body):
        if any(w[0] < cut < w[2] for w in line for cut in boundaries):
            return None
        label = "".join(w[4] for w in line if w[0] < boundaries[0])
        if label.strip():
            labels.append((index,label))
    if not _match_row_labels(rows[1:], labels) or labels[0][0] != 0:
        return None
    # A continuation may add cell lines, but the row labels themselves must
    # appear once each in the exact original sequence.
    if len(body) <= len(labels):
        return None
    ycuts = []
    for index,_ in labels:
        line = body[index]
        center = sum((w[1]+w[3])/2 for w in line)/len(line)
        height = max(w[3]-w[1] for w in line)
        ycuts.append(center - height*.6)
    xedges = [region.x0,*boundaries,region.x1]
    yedges = [*ycuts,region.y1]
    cells = [[[] for _ in rows[0]] for _ in labels]
    boxes = [[[] for _ in rows[0]] for _ in labels]
    import bisect
    raw_blocks = page.get_text("rawdict",clip=region).get("blocks",[])
    sizes = [float(span["size"]) for raw in raw_blocks for line in raw.get("lines",[])
             for span in line.get("spans",[]) if any(char["c"].strip() and char["origin"][0] >= boundaries[0]
                    for char in span.get("chars",[])) and span.get("size")]
    if sizes:
        import statistics
        normal_size = statistics.median(sizes)
        if min(sizes) < normal_size*.8 or max(sizes) > normal_size*1.2:
            return None
    for raw in raw_blocks:
        for line in raw.get("lines",[]):
            for span in line.get("spans",[]):
                size = float(span.get("size") or 8)
                for char in span.get("chars",[]):
                    x,y = char["origin"]
                    center = y - size*.35
                    if center < yedges[0]:
                        continue
                    ri = bisect.bisect_right(yedges,center)-1
                    col = bisect.bisect_right(xedges,x)-1
                    if not 0 <= ri < len(labels) or not 0 <= col < len(rows[0]):
                        return None
                    cells[ri][col].append((y,x,char["c"]))
                    boxes[ri][col].append(list(char["bbox"]))
    candidate = [list(rows[0])]
    evidence = []
    for ri,(cell_row,box_row) in enumerate(zip(cells,boxes),1):
        values = [_native_cell_text(chars) for chars in cell_row]
        source_label = labels[ri - 1][1]
        if Counter(_key(values[0])) != Counter(_key(source_label)):
            return None
        # Some CJK glyphs are composed from a small radical above the base.
        # The positioned source token already supplies the verified row label.
        values[0] = source_label
        candidate.append(values)
        for col,(value,rects) in enumerate(zip(values,box_row)):
            if rects:
                evidence.append({"row":ri,"column":col,"text":value,"page_no":block["page_no"],
                                 "bbox":[min(r[0] for r in rects),min(r[1] for r in rects),
                                         max(r[2] for r in rects),max(r[3] for r in rects)]})
    return {"table":candidate,"cells":evidence,"column_boundaries":boundaries,
            "method":"native_wrapped_rows",
            "source_text":"\n".join("\n".join(row) for row in candidate)}


def _snap_coords(values, tol=1.5):
    clusters = []
    for v in sorted(values):
        if not clusters or v - clusters[-1][-1] > tol:
            clusters.append([v])
        else:
            clusters[-1].append(v)
    return [sum(group) / len(group) for group in clusters]


def _ruled_grid_axes(page, region, expected_rows, expected_cols):
    """Extract snapped vector grid axes from cell rectangles and horizontal/vertical strokes."""
    import fitz

    pad = region + (-2, -2, 2, 2)
    raw_xs = [region.x0, region.x1]
    raw_ys = [region.y0, region.y1]
    drawing_xs, drawing_ys = [], []
    for drawing in page.get_drawings():
        if not pad.intersects(drawing["rect"]):
            continue
        for item in drawing.get("items") or ():
            kind = item[0]
            if kind == "re":
                rect = fitz.Rect(item[1])
                if pad.contains(rect) and rect.width > 4 and rect.height > 4:
                    drawing_xs.extend((rect.x0, rect.x1))
                    drawing_ys.extend((rect.y0, rect.y1))
            elif kind == "l":
                p0, p1 = item[1], item[2]
                rect = fitz.Rect(min(p0.x, p1.x), min(p0.y, p1.y), max(p0.x, p1.x), max(p0.y, p1.y))
                if not pad.contains(rect):
                    continue
                if abs(p0.y - p1.y) <= 1.2 and abs(p0.x - p1.x) > 8:
                    drawing_xs.extend((rect.x0, rect.x1))
                    drawing_ys.append((p0.y + p1.y) / 2)
                elif abs(p0.x - p1.x) <= 1.2 and abs(p0.y - p1.y) > 8:
                    drawing_xs.append((p0.x + p1.x) / 2)
                    drawing_ys.extend((rect.y0, rect.y1))
    if not drawing_xs or not drawing_ys:
        return None
    xs = _snap_coords(raw_xs + drawing_xs)
    ys = _snap_coords(raw_ys + drawing_ys)
    if len(xs) != expected_cols + 1 or len(ys) != expected_rows + 1:
        return None
    # Require actual vector evidence for interior column and row dividers.
    if (not any(xs[0] + 2 < x < xs[-1] - 2 for x in drawing_xs)
            or not any(ys[0] + 2 < y < ys[-1] - 2 for y in drawing_ys)):
        return None
    return xs, ys


def _format_cell_lines(line_entries):
    """Join native PDF line runs inside one ruled cell, checking for non-overlapping spans."""
    if not line_entries:
        return "", True
    # Group spans into visual baselines within the cell while preserving intra-line order.
    ordered = sorted(line_entries, key=lambda entry: (entry[0], entry[1]))
    lines = []
    linear_ok = True
    for y_ref, x0, x1, text in ordered:
        if not lines or abs(y_ref - lines[-1][0]) > 2.5:
            lines.append([y_ref, [(x0, x1, text)]])
        else:
            lines[-1][1].append((x0, x1, text))
    rendered_lines = []
    for _, spans in lines:
        spans.sort(key=lambda s: s[0])
        for (prev_x0, prev_x1, _), (cur_x0, cur_x1, _) in zip(spans, spans[1:]):
            overlap = prev_x1 - cur_x0
            if overlap > 0 and overlap > min(prev_x1 - prev_x0, cur_x1 - cur_x0) * 0.5:
                linear_ok = False
        line_text = "".join(t for _, _, t in spans).strip()
        if line_text:
            rendered_lines.append(line_text)
    joined = "\n".join(rendered_lines)
    # Rejoin CJK soft line-wraps cleanly while keeping spaces around Latin/digits.
    compact = re.sub(r"(?<=[\u3400-\u9fff])\n(?=[\u3400-\u9fff])", "", joined)
    compact = re.sub(r"\n+", " ", compact).strip()
    return compact, linear_ok


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def recover_ruled_matrix(block, page, region):
    """Prove a multi-line ruled table cell-by-cell against PDF vector cell bounds.

    Works for any rectangular table (with or without caption) whose vector lines
    or cell rectangles define the exact (rows+1) x (cols+1) grid. Also repairs
    reduced-size sub/superscript line-displacement bugs (e.g. pdfplumber moving
    a subscript onto the next line) only when every normal-size character stays
    in exact source order and the cell's character multiset is 100% conserved.
    """
    import fitz
    from statistics import median

    rows = block.get("table") or []
    if len(rows) < 2 or len(rows[0]) < 2 or any(len(row) != len(rows[0]) for row in rows):
        return None
    if any(region.intersects(fitz.Rect(info["bbox"])) for info in page.get_image_info()):
        return None
    n_rows, n_cols = len(rows), len(rows[0])
    axes = _ruled_grid_axes(page, region, n_rows, n_cols)
    if not axes:
        return None
    xs, ys = axes
    pad = region + (-2, -2, 2, 2)
    cell_lines = [[[] for _ in range(n_cols)] for _ in range(n_rows)]
    cell_chars = [[[] for _ in range(n_cols)] for _ in range(n_rows)]
    raw = page.get_text("rawdict", clip=pad, flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)
    for raw_block in raw.get("blocks") or []:
        for line in raw_block.get("lines") or []:
            if line.get("dir") != (1.0, 0.0):
                return None
            # Group contiguous characters within each native PDF line by target cell.
            line_cells = defaultdict(list)
            for span in line.get("spans") or []:
                span_size = float(span.get("size") or 0.0)
                for char in span.get("chars") or []:
                    ch = char["c"]
                    if ch in "\ufffd\u0000":
                        return None
                    bx0, by0, bx1, by1 = char["bbox"]
                    oy = char["origin"][1]
                    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
                    if not pad.contains(fitz.Point(cx, cy)):
                        continue
                    if not ch.strip():
                        ci = bisect_right(xs, cx) - 1
                        ri = bisect_right(ys, cy) - 1
                        if 0 <= ri < n_rows and 0 <= ci < n_cols:
                            line_cells[ri, ci].append((bx0, bx1, oy, ch, span_size))
                        continue
                    ci = bisect_right(xs, cx) - 1
                    ri = bisect_right(ys, cy) - 1
                    if not (0 <= ri < n_rows and 0 <= ci < n_cols):
                        return None
                    # Reject characters straddling an interior grid divider.
                    if (ci > 0 and bx0 < xs[ci] - 1.5) or (ci < n_cols - 1 and bx1 > xs[ci + 1] + 1.5):
                        return None
                    if (ri > 0 and by0 < ys[ri] - 1.5) or (ri < n_rows - 1 and by1 > ys[ri + 1] + 1.5):
                        return None
                    cell_chars[ri][ci].append((ch, span_size))
                    line_cells[ri, ci].append((bx0, bx1, oy, ch, span_size))
            for (ri, ci), pieces in line_cells.items():
                ink = [p for p in pieces if p[3].strip()]
                if not ink:
                    continue
                y_ref = sum(p[2] for p in ink) / len(ink)
                x0 = min(p[0] for p in ink)
                x1 = max(p[1] for p in ink)
                text = "".join(p[3] for p in pieces)
                cell_lines[ri][ci].append((y_ref, x0, x1, text))

    candidate = []
    evidence = []
    page_no = page.number + 1
    for ri, row in enumerate(rows):
        out_row = []
        for ci, existing in enumerate(row):
            existing_str = str(existing or "")
            glyphs = cell_chars[ri][ci]
            native_raw = "".join(ch for ch, _ in glyphs)
            native_key = _canonical_cell_key(native_raw)
            existing_key = _canonical_cell_key(existing_str)
            repaired_from = None
            if native_key == existing_key:
                final_val = existing_str
            else:
                sizes = [s for _, s in glyphs if s > 0]
                normal_size = median(sizes) if sizes else 0.0
                has_small = any(0 < s < normal_size * 0.85 for _, s in glyphs)
                normal_only_key = _canonical_cell_key("".join(
                    ch for ch, s in glyphs if s <= 0 or s >= normal_size * 0.85
                ))
                native_text, linear_ok = _format_cell_lines(cell_lines[ri][ci])
                native_fmt_key = _canonical_cell_key(native_text)
                if (has_small and linear_ok
                        and Counter(native_fmt_key) == Counter(existing_key)
                        and _is_subsequence(normal_only_key, existing_key)
                        and not _MATH_AMBIGUOUS_RE.search(existing_str)
                        and not _MATH_AMBIGUOUS_RE.search(native_text)):
                    final_val = native_text
                    repaired_from = existing_str
                else:
                    return None
            out_row.append(final_val)
            if final_val.strip():
                entry = {
                    "row": ri, "column": ci, "text": final_val, "page_no": page_no,
                    "bbox": [round(xs[ci], 2), round(ys[ri], 2), round(xs[ci + 1], 2), round(ys[ri + 1], 2)],
                }
                if repaired_from is not None:
                    entry["repaired_from"] = repaired_from
                evidence.append(entry)
        candidate.append(out_row)

    return {
        "method": "native_ruled_grid",
        "table": candidate,
        "cells": evidence,
        "column_boundaries": [round(x, 2) for x in xs[1:-1]],
        "row_boundaries": [round(y, 2) for y in ys[1:-1]],
        "source_text": "\n".join(cell["text"] for cell in evidence),
    }
