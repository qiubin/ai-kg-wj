"""Additional evidence for wrapped records, spanning headings and shared cells."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
import re
from statistics import median

from app.parsing.three_rule_tables import (
    _glyphs, _gutters, _headers, _key, _lines, _rules, _split_lines, _text,
)


def _table(lines, starts):
    return [[list(column) for column in zip(*lines[i:j])]
            for i, j in zip(starts, starts[1:]+[len(lines)])]


def _group_digits(line, value):
    # Restore a missing thousands space only when the glyph pitch
    # independently marks *every* three-digit boundary and no others.
    digits = [c for c in line if c.text.strip()]
    if len(digits) < 6 or not _key(value).isdigit():
        return value
    gaps = [b.x-a.x for a, b in zip(digits, digits[1:])]
    pitch = median(gaps)
    if pitch <= 0 or any((gap > pitch*1.45) != ((len(digits)-i) % 3 == 0)
                         for i, gap in enumerate(gaps, 1)):
        return value
    return re.sub(r"(?<=\d)(?=(?:\d{3})+$)", " ", _key(value))


def _result(page, header, groups, cuts, ink, method, **extra):
    rows = [header]
    cells = []
    for ri, columns in enumerate(groups, 1):
        row = []
        for ci, column in enumerate(columns):
            value = "\n".join(filter(None, map(_text, column)))
            if len(column) == 1 and method == "native_note_rows":
                value = _group_digits(column[0], value)
            # Keep a fraction wrapped immediately after the slash intact.
            value = re.sub(r"(?<=\d/)\n(?=\d)", "", value)
            row.append(value)
            if value:
                boxes = [c.bbox for line in column for c in line if c.text.strip()]
                cells.append(dict(row=ri, column=ci, text=value, page_no=page.number+1,
                                  bbox=[min(b[0] for b in boxes), min(b[1] for b in boxes),
                                        max(b[2] for b in boxes), max(b[3] for b in boxes)]))
        rows.append(row)
    source = "\n".join(v for row in rows for v in row)
    if Counter(_key(source)) != Counter(c.text for c in ink):
        return None
    return dict(table=rows, cells=cells, method=method, column_boundaries=cuts, source_text=source, **extra)


def _aligned_cuts(body, centers, size):
    """Accept a narrow gutter after punctuation only at a repeated line start."""
    ink = sorted((g for line in body for g in line if g.text.strip()), key=lambda g: g.x)
    cuts = []
    for lo, hi in zip(centers, centers[1:]):
        candidates = []
        for left, right in zip(ink, ink[1:]):
            if not lo < left.x < right.x < hi:
                continue
            if left.text not in ")）、,，" or right.x - left.x < .8 * size:
                continue
            if sum(any(g.text.strip() and abs(g.x-right.x) < .25*size for g in line)
                   for line in body) >= max(3, .6 * len(body)):
                candidates.append((left.x+right.x)/2)
        if len(candidates) != 1:
            return []
        cuts.append(candidates[0])
    return cuts


def _wrapped_records(lines, rows):
    """Only merge fragments when the original labels independently anchor the records."""
    if len(rows[0]) != 3 or len(lines) < 5 or any(len(r) != 3 for r in rows):
        return None
    values = [[_key(_text(c)) for c in row] for row in lines]
    labels = [_key(r[0]) for r in rows[1:] if r[0]]
    starts = []
    for i, row in enumerate(values):
        if all(row):
            if i and values[i-1][0] and values[i-1][0] + row[0] in labels:
                continue
            starts.append(i)
    if len(starts) < 3 or starts[0] != 0 or len(starts) == len(values):
        return None
    groups = _table(lines, starts)
    names = [_key("".join(map(_text, group[0]))) for group in groups]
    if len(set(names)) != len(names):
        return None
    if "".join(names) == "".join(labels):
        # A partial line can be joined only if there is evidence of a
        # continuation, rather than a record with missing cells.
        for group in groups:
            first = _text(group[0][0])
            for j in range(1, len(group[0])):
                label, mid, end = [_text(col[j]) for col in group]
                if label and not (first.count("(") > first.count(")") or label.startswith(("(", "（"))):
                    return None
                if mid and not _text(group[1][j-1]).endswith(("、", ",", "，")):
                    return None
                if end and not mid and not any(_key(r[2]) == _key(end) and not r[0] and not r[1] for r in rows):
                    return None
    else:
        # Uniform two-line records with independent citation anchors.
        if any(len(g[0]) != 2 for g in groups) or len(names) != len(labels):
            return None
        if sum(a == b for a, b in zip(names, labels)) < len(names)-1:
            return None
        for group, name, label in zip(groups, names, labels):
            if name != label and not (_text(group[0][0]).endswith(("、", ",", "，"))
                                      and _key(_text(group[0][1])) == label):
                return None
            if not re.search(r"\[\d+(?:[-,，–]\d+)*\]", _key("".join(map(_text, group[1])))):
                return None
    return groups


def _footnoted_records(page, region, header, lines, rows, cuts, ink, size):
    import fitz

    # Alphabetic superscripts must correspond to actual note markers.
    markers = [c for row in lines for c in row if c.size < .8*size and c.text.strip()]
    if not markers or any(not re.fullmatch("[a-z]", c.text) or c.x <= cuts[-1] for c in markers):
        return None
    area = fitz.Rect(region.x0, region.y1, region.x1, region.y1 + 2*size)
    note = sorted(_glyphs(page, area), key=lambda c: c.x)
    if not _text(note).startswith(("注:", "注：", "Note:")):
        return None
    if {c.text for c in markers} != {c.text for c in note if c.size < .8*size and c.text.strip()}:
        return None
    cells = []
    for line in lines:
        row = [[] for _ in header]
        for char in line:
            row[bisect_right(cuts, char.x)].append(char)
        cells.append(row)
    starts = [i for i, row in enumerate(cells) if all(map(_text, row))]
    if len(starts) < 3 or starts[0] != 0:
        return None
    if any(any(map(_text, row[1:])) for i, row in enumerate(cells) if i not in starts):
        return None
    groups = _table(cells, starts)
    keys = [(_key(_text(g[0][0])), _key(_text(g[1][0]))) for g in groups]
    if len(set(keys)) != len(keys) or any(not re.search(r"\d", key) for _, key in keys):
        return None
    anchor_values = [_key(_text(g[-1][0])) for g in groups]
    if anchor_values != [_key(r[-1]) for r in rows[1:] if r[-1]]:
        return None
    if not all(any(c.size < .8*size and c.text.strip() for c in g[-1][0]) for g in groups):
        return None
    return _result(page, header, groups, cuts, ink, "native_note_rows", footnote=_text(note))


def _shared_pair(page, header, body, rows, centers, size, ink):
    """Represent horizontally aligned, vertically centered values only once."""
    if len(header) < 4 or len(rows) < 5 or any(len(r) != len(header) for r in rows):
        return None
    cuts = _gutters([body], centers, size)
    if not cuts or any(c.size < .8*size and c.text.strip() for c in body):
        return None
    cols = [_lines([c for c in body if bisect_right(cuts, c.x) == i], size) for i in range(len(header))]
    labels = cols[1]
    if len(labels) != len(rows)-1 or len(labels) % 2 or len(cols[0])*2 != len(labels):
        return None
    names = [_key(_text(line)) for line in labels]
    if len(set(names[:2])) != 2 or names != names[:2]*(len(names)//2):
        return None
    if names != [_key(r[1]) for r in rows[1:]]:
        return None
    def baseline(line):
        return median(g.y for g in line if g.text.strip())
    groups, shared = [], []
    for i in range(0, len(labels), 2):
        top, bottom = map(baseline, labels[i:i+2])
        if (bottom-top < size or abs(baseline(cols[0][i//2])-top) > .3*size
                or _key(_text(cols[0][i//2])) != _key(rows[i+1][0]) or rows[i+2][0]):
            return None
        data = [[line for line in col if top-.3*size <= baseline(line) <= bottom+.3*size]
                for col in cols[2:]]
        for j, col in enumerate(data, 2):
            if [_key(_text(line)) for line in col] != [_key(r[j]) for r in rows[i+1:i+3] if r[j]]:
                return None
        if all(len(col) == 2 and abs(baseline(col[0])-top) < .3*size
               and abs(baseline(col[1])-bottom) < .3*size for col in data):
            groups.extend([[[cols[0][i//2]] if k == 0 else [], [labels[i+k]], *[[col[k]] for col in data]]
                           for k in range(2)])
        elif all(len(col) == 1 and abs(baseline(col[0])-(top+bottom)/2) < .22*size for col in data):
            shared.append(dict(row=len(groups)+1, labels=names[i:i+2], columns=list(range(2, len(header)))))
            groups.append([[cols[0][i//2]], labels[i:i+2], *data])
        else:
            return None
    if not shared or len(shared) == len(groups):
        return None
    return _result(page, header, groups, cuts, ink, "native_shared_values", shared_rows=shared)


def _spanning_header(block, page, region, rows):
    import fitz

    rules = sorted((d["rect"] for d in page.get_drawings() if d["type"] == "s"
                    and d["rect"].height <= .5 and region.y0-20 < d["rect"].y0 < region.y1
                    and d["rect"].x0 >= region.x0-1 and d["rect"].x1 <= region.x1+1),
                   key=lambda r: r.y0)
    full = [r for r in rules if r.width >= region.width-6]
    partial = [r for r in rules if r not in full]
    if len(full) != 3 or not partial or any(not full[0].y0 < r.y0 < full[1].y0 for r in partial):
        return None
    box = fitz.Rect(region.x0, full[0].y0-1, region.x1, region.y1)
    if any(box.intersects(fitz.Rect(i["bbox"])) for i in page.get_image_info()):
        return None
    glyphs = _glyphs(page, box)
    ink = [g for g in glyphs if g.text.strip()]
    if not ink or any(g.y < full[0].y0 or g.y > full[2].y0 for g in ink):
        return None
    size = median(g.size for g in ink)
    head = [g for g in glyphs if g.y < full[1].y0]
    parents = []
    for rule in partial:
        parent = [g for g in head if rule.x0 <= g.x < rule.x1 and g.y < rule.y0]
        if not _text(parent) or len(_lines(parent, size)) != 1:
            return None
        parents.append((rule, _text(sorted(parent, key=lambda g:g.x))))
        head = [g for g in head if g not in parent]
    headings = _headers(head, rows[0], size)
    if not headings:
        return None
    header, centers = headings
    body = _lines([g for g in glyphs if g.y >= full[1].y0], size)
    cuts = _gutters(body, centers, size)
    if not cuts:
        return None
    lines = _split_lines(body, cuts, size)
    starts = [i for i, line in enumerate(lines) if _text(line[0])]
    labels = list(dict.fromkeys(_key(row[0]) for row in rows[1:] if row[0]))
    if (len(starts) < 3 or starts[0] != 0 or [_key(_text(lines[i][0])) for i in starts] != labels
            or any(not all(map(_text, lines[i])) for i in starts)):
        return None
    groups = _table(lines, starts)
    # Count the parent glyphs once each, before projecting them onto their children.
    children = Counter(g.text for g in ink)
    for _, title in parents:
        children.subtract(_key(title))
    plain = [g for g in head if g.text.strip()] + [g for g in ink if g.y >= full[1].y0]
    if Counter(g.text for g in plain) != children:
        return None
    result = _result(page, header, groups, cuts, plain, "native_group_headers")
    if not result:
        return None
    assignments = {}
    for rule, title in parents:
        index = [i for i, x in enumerate(centers) if rule.x0 <= x <= rule.x1]
        if len(index) < 2 or any(i in assignments for i in index):
            return None
        for i in index:
            assignments[i] = title
    result["column_groups"] = [{"column": i, "title": title} for i, title in assignments.items()]
    result["bbox"] = list(box)
    result["table"][0] = [f"{assignments[i]} / {name}" if i in assignments and assignments[i] != name else name
                          for i, name in enumerate(header)]
    return result


def recover_multirow(block, page, region):
    meta = block.get("metadata") or {}
    rows = meta.get("original_table") or block.get("table") or []
    if not meta.get("table_caption") or len(rows) < 3 or not 3 <= len(rows[0]) <= 10:
        return None
    rules = _rules(page, region)
    if not rules:
        return _spanning_header(block, page, region, rows)
    chars = _glyphs(page, region)
    ink = [g for g in chars if g.text.strip()]
    if not ink or any(not rules[0] < g.y < rules[2] for g in ink):
        return None
    size = median(g.size for g in ink)
    headings = _headers([g for g in chars if g.y < rules[1]], rows[0], size)
    if not headings or not all(rows[0]):
        return None
    header, centers = headings
    body = [g for g in chars if g.y >= rules[1]]
    lines = _lines(body, size)
    if len(header) >= 4 and len(rows) >= 5:
        shared = _shared_pair(page, header, body, rows, centers, size, ink)
        if shared:
            return shared
    if not lines:
        return None
    cuts = _gutters(lines, centers, size) or _aligned_cuts(lines, centers, size)
    if not cuts:
        return None
    split = _split_lines(lines, cuts, size)
    if not split:
        return _footnoted_records(page, region, header, lines, rows, cuts, ink, size)
    groups = _wrapped_records(split, rows)
    if not groups:
        return None
    return _result(page, header, groups, cuts, ink, "native_wrapped_records")
