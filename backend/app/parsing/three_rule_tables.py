"""Conservative recovery of unshaded three-rule PDF tables.

Use horizontal rules to define the header and body, then require a single
uninterrupted gutter between every two headings. A column of numbered
items is read independently of the other columns, never zipped by baseline.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import re
from statistics import median


@dataclass(frozen=True)
class Glyph:
    x: float
    y: float
    text: str
    size: float
    bbox: tuple


def _key(text):
    return "".join(text.split())


def _rules(page, region):
    rules = []
    for draw in page.get_drawings():
        r = draw["rect"]
        if r.y0 < region.y0 or r.y1 > region.y1 or r.x1 <= region.x0 or r.x0 >= region.x1:
            continue
        if draw["type"] != "s" or r.height > .5:
            return None
        if abs(r.x0 - region.x0) > 3 or abs(r.x1 - region.x1) > 3:
            return None
        rules.append(r.y0)
    rules.sort()
    if (len(rules) != 3 or rules[0] - region.y0 > 6 or region.y1 - rules[-1] > 6
            or rules[1] - rules[0] < 6 or rules[2] - rules[1] < 15):
        return None
    return rules


def _glyphs(page, region):
    import fitz

    chars = []
    clip = region + (-2, -2, 2, 2)
    raw = page.get_text("rawdict", clip=clip, flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)
    for block in raw["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    x, y = char["origin"]
                    if not region.contains(fitz.Point(x, y)):
                        continue
                    if line["dir"] != (1., 0.) or char["c"] in "\ufffd\u0000":
                        return []
                    chars.append(Glyph(x, y, char["c"], span["size"], char["bbox"]))
    return chars


def _lines(chars, size):
    """Cluster normal letters first. Only explicit reference marks may be raised."""
    bands = []
    extra = []
    for g in sorted(chars, key=lambda c: c.y):
        if g.size < .8 * size or not g.text.strip():
            extra.append(g)
            continue
        if g.size > 1.25 * size:
            return []
        if not bands or g.y - bands[-1][0].y > .38 * size:
            bands.append([])
        bands[-1].append(g)
    if not bands:
        return []
    centers = [median(g.y for g in band) for band in bands]
    if any(b - a < .85 * size for a, b in zip(centers, centers[1:])):
        return []
    for g in extra:
        i = min(range(len(bands)), key=lambda j: abs(g.y - centers[j]))
        if g.text.strip() and not 0 < centers[i] - g.y < .7 * size:
            return []
        bands[i].append(g)
    for band in bands:
        band.sort(key=lambda c: c.x)
    return bands


def _text(chars):
    text = " ".join("".join(c.text for c in chars).split())
    return re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])", "", text)


def _headers(chars, expected, size):
    # Split columns before ordering the baselines: a centered heading can
    # sit halfway between the two lines of a neighboring wrapped heading.
    groups = []
    for g in sorted((c for c in chars if c.text.strip()), key=lambda c: c.x):
        if not groups or g.x - groups[-1][-1].x > 1.35 * size:
            groups.append([])
        groups[-1].append(g)
    if expected is None:
        if not 3 <= len(groups) <= 10:
            return None
        expected = [""] * len(groups)
    elif len(groups) != len(expected) or sum(bool(c) for c in expected) < 2:
        return None
    centers = [(group[0].x + group[-1].x + size) / 2 for group in groups]
    edges = [(a[-1].x + size + b[0].x) / 2 for a, b in zip(groups, groups[1:])]
    values = []
    for i, label in enumerate(expected):
        lines = _lines([c for c in chars if bisect_right(edges, c.x + .4 * size) == i], size)
        value = "\n".join(map(_text, lines))
        if not value or len(lines) > 2 or (label and _key(value) != _key(label)):
            return None
        values.append(value)
    if len(set(values)) != len(values):
        return None
    return values, centers


def _gutters(body, centers, size):
    # Use origins instead of glyph boxes. In some PDFs even a narrow
    # punctuation mark occupies the font's entire em square.
    ink = sorted((c for line in body for c in line if c.text.strip()), key=lambda c: c.x)
    gaps = []
    for a, b in zip(ink, ink[1:]):
        if b.x - a.x > 1.25 * size:
            gaps.append((a.x + size + b.x) / 2)
    edges = []
    for left, right in zip(centers, centers[1:]):
        cuts = [x for x in gaps if left < x < right]
        if not cuts:
            # A half-width closing parenthesis next to a consistently
            # left-aligned column may leave less than an em of white space.
            cuts = [(a.x + b.x) / 2 for a, b in zip(ink, ink[1:])
                    if left < a.x < b.x < right and a.text == ")" and b.x - a.x > size
                    and all(any(abs(c.x - b.x) < .15 * size for c in line if c.text.strip())
                            for line in body)]
        if len(cuts) != 1:
            return []
        edges.append(cuts[0])
    return edges


def _split_lines(lines, cuts, size):
    rows = []
    for line in lines:
        row = [[] for _ in range(len(cuts)+1)]
        for g in line:
            row[bisect_right(cuts, g.x)].append(g)
        for cell in row:
            raised = [g for g in cell if g.size < .8 * size and g.text.strip()]
            if raised and not re.fullmatch(r"\*|\[\d+(?:[-,，–]\d+)*\]", _text(raised)):
                return []
        rows.append(row)
    return rows


_MARK = re.compile(r"^(?:[（(](\d{1,3})[)）]|([•·▪]))")


def _independent_lists(rows, size):
    """Require complete marker sequences and hanging indents in every column."""
    columns = []
    for column in zip(*rows):
        items = []
        origin = None
        kind = None
        for line in column:
            text = _text(line)
            if not text:
                continue
            x = next(g.x for g in line if g.text.strip())
            marker = _MARK.match(text)
            if marker:
                current = marker[2] or "number"
                if not items:
                    origin, kind = x, current
                if (abs(x - origin) > .4 * size or current != kind
                        or (marker[1] and int(marker[1]) != len(items)+1)):
                    return None
                items.append([line])
            elif not items or x - origin < .5 * size:
                return None
            else:
                items[-1].append(line)
        if len(items) < 2:
            return None
        columns.append(items)
    # Equally long sequences could be paired records. Do not reinterpret
    # their relationship without another source of evidence.
    return columns if len(set(map(len, columns))) > 1 else None


def _bullet_rows(lines, rows, size):
    """A wrapped label must also exist verbatim in the model's first column."""
    labels = [(i, next(g.x for g in row[0] if g.text.strip())) for i, row in enumerate(lines)
              if _text(row[0])]
    left = min(x for _, x in labels)
    starts = [i for i, x in labels if x - left < .45 * size]
    if len(starts) < 2 or starts[0] != 0:
        return None
    known = {_key(row[0]) for row in rows[1:] if row}
    names = []
    for start, end in zip(starts, starts[1:] + [len(lines)]):
        group = lines[start:end]
        label = [_key(_text(row[0])) for row in group if _text(row[0])]
        if len(label) > 1 and "".join(label) not in known:
            return None
        names.append("".join(label))
        items = [row[1] for row in group if _MARK.match(_text(row[1]))]
        if len(items) < 2 or items[0] is not group[0][1]:
            return None
        x0 = next(g.x for g in items[0] if g.text.strip())
        for row in group:
            if not _text(row[1]):
                return None
            x = next(g.x for g in row[1] if g.text.strip())
            if _MARK.match(_text(row[1])):
                if abs(x - x0) > .4 * size:
                    return None
            elif x - x0 < .5 * size:
                return None
    if len(set(names)) != len(names) or sum(name in known for name in names) < 2:
        return None
    return starts


def _row_groups(lines, rows, header, size):
    values = [list(map(_text, row)) for row in lines]
    if not all(values[0]):
        return None
    # A missing model header may be restored only when every body value
    # independently matches the original matrix in its exact position.
    if not all(rows[0]):
        if not all(all(row) for row in values) or len(rows) != len(values)+1:
            return None
        if any(list(map(_key, a)) != list(map(_key, b)) for a, b in zip(rows[1:], values)):
            return None
        return list(range(len(lines)))
    if len(header) == 2:
        if _MARK.match(values[0][1]):
            return _bullet_rows(lines, rows, size)
        starts = [i for i, row in enumerate(values) if row[0]]
        # Use a row label as an anchor only when the description also
        # starts there. Accept continuation lines with explicit list marks
        # or references, not unlabeled stretches of prose.
        if any(not values[i][1] for i in starts):
            return None
        labels = [_key(values[i][0]) for i in starts]
        original = [_key(row[0]) for row in rows[1:] if row and row[0]]
        if (len(starts) < 2 or len(set(labels)) != len(labels)
                or labels != list(dict.fromkeys(original))):
            return None
        if any(not re.search(r"\[[\d,，–-]+\]$", r[1]) for r in values):
            return None
        return starts
    # A grouped label can be absent in the first column. The next column
    # identifies the row, and only the last column may continue below it.
    starts = [i for i, row in enumerate(values) if all(row[1:])]
    if len(starts) < 2 or not any(not values[i][0] for i in starts):
        return None
    if any(any(row[:-1]) and i not in starts for i, row in enumerate(values)):
        return None
    if len(starts) == len(lines):
        # The first two columns may have been joined. Require at least
        # two independent numeric anchors per row, never override a value.
        if len(rows) != len(lines)+1:
            return None
        for old, new in zip(rows[1:], values):
            if (len(old) != len(new) or sum(bool(re.search(r"\d", c)) for c in old[2:]) < 2
                    or any(a and _key(a) != _key(b) for a, b in zip(old[2:], new[2:]))
                    or (old[1] and _key(old[1]) != _key(new[1]))
                    or not _key(new[0]+new[1]).startswith(_key(old[0]))):
                return None
    else:
        # Require repeated two-line records, with a value on the second
        # baseline and a predicate on the first or second. Refuse isolated
        # numbers centered between records and inconsistent row heights.
        if len(header) != 3 or len(lines) != 2 * len(starts) or starts != list(range(0, len(lines), 2)):
            return None
        seen = set()
        group = ""
        for i in starts:
            label, key, first = values[i]
            group = label or group
            tail = values[i+1][-1]
            if ((group, key) in seen or not re.search(r"[<>≤≥]", first + tail)
                    or not re.search(r"\d", tail)):
                return None
            seen.add((group, key))
    return starts


def _parallel_rows(lines):
    """Unique labels plus either a dense grid or a repeated checklist."""
    values = [list(map(_text, row)) for row in lines]
    labels = [row[0] for row in values]
    if len(lines) < 3 or not all(labels) or len(set(labels)) != len(labels):
        return None
    if not all(all(row) for row in values):
        marks = [cell for row in values for cell in row[1:] if cell]
        if (any(not any(row[1:]) for row in values)
                or any(not any(col) for col in list(zip(*values))[1:])
                or sum(v in ("✓", "√", "✔", "×") for v in marks) < len(marks) * .6
                or any(len(v) > 4 for v in marks)):
            return None
    return list(range(len(lines)))


def detect_parallel_tables(page, captions):
    """Interleaved left and right rules cannot be grouped by page y alone."""
    import fitz

    pairs = [(a, b) for a in captions for b in captions if a[2] < b[0] and abs(a[1] - b[1]) <= 3]
    if not pairs or not hasattr(page, "get_drawings"):
        return []
    spans = defaultdict(list)
    for drawing in page.get_drawings():
        r = drawing["rect"]
        if drawing["type"] == "s" and r.height <= .5 and r.width > 60:
            spans[round(r.x0), round(r.x1)].append(r.y0)
    results = []
    for pair in pairs:
        candidates = []
        for caption in pair:
            for (left, right), levels in spans.items():
                if not left <= caption[0] < caption[2] <= right:
                    continue
                below = sorted(y for y in levels if y >= caption[3] - 1)
                if len(below) < 3 or below[0] - caption[3] > 12:
                    continue
                box = fitz.Rect(left-2, below[0]-2, right+2, below[2]+2)
                if any(box.intersects(fitz.Rect(i["bbox"])) for i in page.get_image_info()):
                    continue
                meta = dict(table_caption=caption[4], table_method="native_parallel_grid")
                result = recover_three_rule_matrix({"metadata": meta}, page, box)
                if result:
                    candidates.append(dict(rect=tuple(box), matrix=result.pop("table"),
                                           method=meta["table_method"], native_matrix=result))
        if (len(candidates) == 2 and candidates[0]["rect"][2] < candidates[1]["rect"][0]
                and not any(fitz.Rect(c["rect"]).intersects(fitz.Rect(r["rect"]))
                            for c in candidates for r in results)):
            results.extend(candidates)
    return results


def recover_three_rule_matrix(block, page, region):
    meta = block.get("metadata") or {}
    parallel = meta.get("table_method") == "native_parallel_grid"
    previous = (meta.get("native_matrix") or {}).get("method")
    repeated = previous in ("native_column_lists", "native_three_rule")
    rows = (meta.get("original_table") if repeated else None) or block.get("table") or []
    if not meta.get("table_caption") or (not parallel and (len(rows) < 3 or not 2 <= len(rows[0]) <= 10)):
        return None
    rules = _rules(page, region)
    if not rules:
        return None
    chars = _glyphs(page, region)
    ink = [g for g in chars if g.text.strip()]
    if not ink or any(not rules[0] < g.y < rules[2] for g in ink):
        return None
    size = median(g.size for g in ink)
    if size <= 0:
        return None
    head = [g for g in chars if g.y < rules[1]]
    body = _lines([g for g in chars if g.y >= rules[1]], size)
    headings = _headers(head, None if parallel else rows[0], size)
    if not headings or len(body) < 2:
        return None
    header, centers = headings
    cuts = _gutters(body, centers, size)
    if not cuts:
        return None
    lines = _split_lines(body, cuts, size)
    if not lines:
        return None
    evidence = []
    matrix = [header]
    lists = _independent_lists(lines, size)
    if lists:
        groups = [lists]
        method = "native_column_lists"
    else:
        if any(_MARK.match(_text(line[0])) for line in lines):
            return None
        starts = _parallel_rows(lines) if parallel else _row_groups(lines, rows, header, size)
        if not starts:
            return None
        groups = [[[list(cell)] for cell in zip(*lines[i:j])] for i, j in zip(starts, starts[1:]+[len(lines)])]
        method = "native_parallel_grid" if parallel else "native_three_rule"
    for ri, group in enumerate(groups, 1):
        values = []
        for ci, items in enumerate(group):
            parts = []
            for item in items:
                value = "\n".join(filter(None, map(_text, item)))
                if not value:
                    continue
                parts.append(value)
                boxes = [g.bbox for line in item for g in line if g.text.strip()]
                evidence.append(dict(row=ri, column=ci, text=value, page_no=page.number+1,
                                     bbox=[min(b[0] for b in boxes), min(b[1] for b in boxes),
                                           max(b[2] for b in boxes), max(b[3] for b in boxes)]))
                if lists:
                    evidence[-1]["item_index"] = len(parts)-1
            values.append("\n".join(parts))
        matrix.append(values)
    text = "\n".join(cell for row in matrix for cell in row)
    if (repeated or parallel) and block.get("table") and matrix != block["table"]:
        return None
    if Counter(_key(text)) != Counter(g.text for g in ink):
        return None
    return dict(method=method, table=matrix, cells=evidence, column_boundaries=cuts, source_text=text)
