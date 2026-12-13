"""Use repeated vector fill boundaries and native glyphs to read striped tables."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
import re
from statistics import median


METHOD = "native_striped_grid"


def _grouped_grid(rows, xs, top, header, end, spans):
    """Alternating whole row groups, with a partial rule below a shared heading."""
    rules = [(left, right, y) for (left, right), levels in spans.items() for y in levels
             if top < y < header and left >= xs[0] - 1 and right <= xs[-1] + 1]
    if len(rules) != 1:
        return None
    left, right, y = rules[0]
    start, stop = (min(range(len(xs)), key=lambda i: abs(xs[i] - x)) for x in (left, right))
    if stop - start < 2 or abs(xs[start] - left) > 1 or abs(xs[stop] - right) > 1:
        return None
    ys = [top, header]
    for row in sorted(rows, key=lambda row: row[0].y0):
        if len(row) != len(xs) - 1 or any(
            abs(r.x0 - xs[i]) > .5 or abs(r.x1 - xs[i+1]) > .5
            or abs(r.y0 - row[0].y0) > .25 or abs(r.y1 - row[0].y1) > .25
            for i, r in enumerate(row)
        ):
            return None
        ys.extend([row[0].y0, row[0].y1])
    ys.append(end)
    if any(b - a < 6 for a, b in zip(ys, ys[1:])):
        return None
    return xs, ys, [], (start, stop, y)


def _grids(page):
    # Group by horizontal span, not by page width. Rules from the other
    # column of a journal must not break up a three-rule table.
    spans = defaultdict(list)
    fills = []
    for drawing in page.get_drawings():
        rect = drawing["rect"]
        if drawing["type"] == "s" and rect.height < .5 and rect.width > 60:
            spans[round(rect.x0), round(rect.x1)].append(rect.y0)
        items = drawing["items"]
        if drawing["type"] == "f" and len(items) == 1 and items[0][0] == "re" and rect.height > 5:
            fills.append(rect)
    for (left, right), levels in spans.items():
        levels.sort()
        for top, header, end in zip(levels, levels[1:], levels[2:]):
            if header - top < 6 or end - header < 30:
                continue
            bands = defaultdict(list)
            for r in fills:
                if (r.y0 >= header - .2 and r.y1 <= end + .2
                        and r.x0 >= left - 1 and r.x1 <= right + 1):
                    bands[round(r.y0, 1)].append(r)
            if len(bands) < 2:
                continue
            rows = [sorted(row, key=lambda r: r.x0) for row in bands.values()]
            first = min(rows, key=len)
            if not 3 <= len(first) <= 12 or sum(len(row) == len(first) for row in rows) < .8 * len(rows):
                continue
            xs = [r.x0 for r in first] + [first[-1].x1]
            if abs(xs[0] - left) > 1 or abs(xs[-1] - right) > 1:
                continue
            grouped = _grouped_grid(rows, xs, top, header, end, spans)
            if grouped:
                yield grouped
                continue
            if len(bands) < 3:
                continue
            count = round((end - header) / first[0].height)
            if not 5 <= count <= 150:
                continue
            step = (end - header) / count
            if not .5 <= (header - top) / step <= 4:
                continue
            seams = []
            for row in rows:
                cuts = [r.x0 for r in row] + [row[-1].x1]
                index = round((row[0].y0 - header) / step)
                if (abs(cuts[0] - xs[0]) > .5 or abs(cuts[-1] - xs[-1]) > .5
                        or any(abs(r.height - step) > .25 or abs(r.y0 - header - index * step) > .35
                               or abs(r.x1 - cuts[i+1]) > .5 for i, r in enumerate(row))
                        or any(min(abs(x - cut) for cut in cuts) > .5 for x in xs)):
                    break
                # A fill may itself consist of adjacent tiles. Never ignore a
                # shifted boundary. Extra seams need independent text evidence.
                seams.extend((index + 1, cut) for cut in cuts if min(abs(x - cut) for x in xs) > .5)
            else:
                yield xs, [top, *(header + i * step for i in range(count + 1))], seams, None


# Unambiguous top/bottom compositions (IDS ⿱), including U+44EC
# https://www.cns11643.gov.tw/wordView.jsp?ID=941380
_STACKED = {"艹卓": "䓬", "艹化": "花", "艹早": "草", "艹心": "芯",
            "艹本": "苯", "艹青": "菁"}


def _compose(chars):
    """A reduced radical must sit above a base inside one full-width slot."""
    items = sorted(chars)
    for i in range(1, len(items)-2):
        left, base, mark, right = items[i-1:i+3]
        value = _STACKED.get(mark[2]+base[2])
        if not value or not left[2].strip() or not right[2].strip():
            continue
        x, y, _, size = base
        step = right[0]-x
        if (step > 0 and .9*step < x-left[0] < 1.1*step
                and all(.88*step < c[3] < 1.12*step and abs(c[1]-y) < .12*step for c in (left, right))
                and .65*step <= size <= step and .3*step <= mark[3] <= .7*step
                and .35*step < y-mark[1] < .75*step and .05*step < mark[0]-x < .32*step):
            return items[:i] + [(x, y, value, step)] + items[i+2:], mark[2]+base[2], value
    return None


def _cell(chars, header):
    """Order wrapped headers by baseline. Never linearize ambiguous math as a verified value."""
    ink = [c for c in chars if c[2].strip()]
    if not ink:
        return "", False
    size = median(c[3] for c in ink)
    tolerance = size * .35
    if not header:
        body = [y for _, y, c, s in ink if not (c in "*†‡※" and s < .85 * size)]
        ambiguous = bool(body and max(body) - min(body) > tolerance)
        return " ".join("".join(c[2] for c in sorted(chars)).split()), ambiguous

    lines = []
    for glyph in sorted(ink, key=lambda c: c[1]):
        if not lines or glyph[1] - lines[-1][0][1] > tolerance:
            lines.append([])
        lines[-1].append(glyph)
    for glyph in chars:
        if not glyph[2].strip():
            min(lines, key=lambda line: abs(line[0][1] - glyph[1])).append(glyph)
    value = "\n".join(" ".join("".join(c[2] for c in sorted(line)).split()) for line in lines)
    ambiguous = (any(b[0][1] - a[0][1] < .65 * size for a, b in zip(lines, lines[1:]))
                 or any(value.count(a) != value.count(b) for a, b in (("(", ")"), ("（", "）"), ("[", "]"))))
    return value, ambiguous


def _continuous_seams(seams, cells, xs):
    # A token spanning each extra cut (e.g. a numeric range) contradicts
    # that cut being a column separator. Empty cells alone prove nothing.
    crossed = set()
    for ri, cut in seams:
        ink = sorted(c for c in cells[ri, bisect_right(xs, cut)-1] if c[2].strip())
        if not ink:
            continue
        if not any(x < cut <= xx and xx - x < 1.1 * size and (ch in "-~–～/" or right in "-~–～/")
                   for (x, _, ch, size), (xx, _, right, _) in zip(ink, ink[1:])):
            return False
        crossed.add(cut)
    return all(cut in crossed for _, cut in seams)


def _extract_caption(caption_chars, top_y, step):
    """Extract a 1-line or 2-line table caption immediately above `top_y`, ignoring earlier prose."""
    ink = [c for c in caption_chars if c[2].strip()]
    if not ink:
        return None
    size = median(c[3] for c in ink)
    tolerance = size * .35
    lines = []
    for glyph in sorted(ink, key=lambda c: c[1]):
        if not lines or glyph[1] - lines[-1][0][1] > tolerance:
            lines.append([])
        lines[-1].append(glyph)
    for glyph in caption_chars:
        if not glyph[2].strip():
            min(lines, key=lambda line: abs(line[0][1] - glyph[1])).append(glyph)
    line_texts = [" ".join("".join(c[2] for c in sorted(line)).split()) for line in lines]
    line_ys = [median(c[1] for c in line if c[2].strip()) for line in lines]
    if top_y - line_ys[-1] > max(20, step):
        return None
    caption_re = re.compile(r"^(?:续?表|Table)\s*\d+", re.I)
    if caption_re.match(line_texts[-1]):
        start_idx = len(lines) - 1
    elif (len(lines) >= 2 and caption_re.match(line_texts[-2])
          and .65 * size <= line_ys[-1] - line_ys[-2] <= 2.2 * size):
        start_idx = len(lines) - 2
    else:
        return None
    selected = lines[start_idx:]
    sel_ys = line_ys[start_idx:]
    if any(b - a < .65 * size for a, b in zip(sel_ys, sel_ys[1:])):
        return None
    joined = "\n".join(line_texts[start_idx:])
    if any(joined.count(a) != joined.count(b) for a, b in (("(", ")"), ("（", "）"), ("[", "]"))):
        return None
    title = re.sub(r"(?<=[\u3400-\u9fff])\n(?=[\u3400-\u9fff])", "", joined)
    title = re.sub(r"\n+", " ", title).strip()
    title = re.sub(r"^(续?表)\s+(?=\d)", r"\1", title)
    cap_top = min(c[1] for line in selected for c in line if c[2].strip()) - size * 1.1
    if start_idx > 0:
        cap_top = max(cap_top, line_ys[start_idx - 1] + size * .35)
    else:
        cap_top = min(cap_top, top_y - max(20, step))
    return title, cap_top


def _read_grid(page, xs, ys, seams, group):
    import fitz

    step = ys[1] - ys[0] if group else ys[2] - ys[1]
    scan_area = fitz.Rect(xs[0] - 2.1, ys[0] - max(36, step * 1.8), xs[-1] + 2.1, ys[-1] + min(6, step * .4))
    body_area = fitz.Rect(xs[0] - 2.1, ys[0], xs[-1] + 2.1, ys[-1] + min(6, step * .4))
    if any(body_area.intersects(fitz.Rect(i["bbox"])) for i in page.get_image_info()):
        return None
    cells = defaultdict(list)
    shared = []
    caption = []
    raw = page.get_text("rawdict", clip=scan_area + (-2, -2, 2, 2),
                        flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)
    for block in raw["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    x, y = char["origin"]
                    if not scan_area.contains(fitz.Point(x, y)):
                        continue
                    c = char["c"]
                    if line["dir"] != (1., 0.) or c == "\ufffd":
                        return None
                    if y < ys[0]:
                        caption.append((x, y, c, span["size"]))
                        continue
                    row = bisect_right(ys, y) - 1
                    # Closing punctuation may hang slightly past a header
                    # boundary. Use its writing origin in that case.
                    center = x if row == 0 and c in ")）]" else x + span["size"] * .45
                    col = bisect_right(xs, center) - 1
                    if group and row == 0 and group[0] <= col < group[1] and y < group[2]:
                        shared.append((x, y, c, span["size"]))
                        continue
                    if not 0 <= col < len(xs) - 1 or not 0 <= row < len(ys) - 1:
                        if not c.strip():
                            continue
                        return None
                    cells[row, col].append((x, y, c, span["size"]))
    cap_info = _extract_caption(caption, ys[0], step)
    if not cap_info:
        return None
    title, cap_top = cap_info
    area = fitz.Rect(xs[0] - 2.1, cap_top, xs[-1] + 2.1, ys[-1] + min(6, step * .4))
    if any(area.intersects(fitz.Rect(i["bbox"])) for i in page.get_image_info()):
        return None
    if not _continuous_seams(seams, cells, xs):
        return None
    if group:
        start, stop, divider = group
        parent, uncertain = _cell(shared, header=False)
        if not parent or uncertain:
            return None
        # Several separate labels above the rule are not one spanning label.
        ink = sorted(c for c in shared if c[2].strip())
        if any(b[0] - a[0] > 2 * a[3] for a, b in zip(ink, ink[1:])):
            return None
    matrix, evidence, uncertain_cells = [], [], []
    for ri in range(len(ys) - 1):
        row = []
        for ci in range(len(xs) - 1):
            value, uncertain = _cell(cells[ri, ci], header=ri == 0 or bool(group))
            repair = None
            if uncertain and ri and not group:
                composed = _compose(cells[ri, ci])
                if composed:
                    normalized, parts, symbol = composed
                    candidate, ambiguous = _cell(normalized, header=False)
                    if not ambiguous:
                        repair = {"original": value, "components": "⿱"+parts, "symbol": symbol}
                        value, uncertain = candidate, False
            if group and ri and not ci and "\n" in value:
                # More than one row label in a band means that the unfilled
                # gap is not a single record. Never glue its rows together.
                return None
            if group and not ri and start <= ci < stop and value:
                value = parent + " / " + value
            row.append(value)
            if uncertain:
                uncertain_cells.append([ri, ci])
            if value:
                evidence.append(dict(row=ri, column=ci, text=value, page_no=page.number + 1,
                                     bbox=[xs[ci], ys[ri], xs[ci + 1], ys[ri + 1]]))
                if repair:
                    evidence[-1]["composition"] = repair
                if uncertain or repair:
                    evidence[-1]["glyphs"] = [
                        {"origin": [x, y], "text": c, "size": size}
                        for x, y, c, size in cells[ri, ci] if c.strip()
                    ]
        if not row[0] or (not ri and not all(row)):
            return None
        matrix.append(row)
    # Allow isolated section labels, never a list of single-cell rows.
    if sum(any(row[1:]) for row in matrix[1:]) < .75 * (len(matrix) - 1):
        return None
    grid = {"method": METHOD, "cells": evidence, "column_boundaries": xs[1:-1],
            "uncertain_cells": uncertain_cells}
    if group:
        grid["column_group"] = {"text": parent, "columns": list(range(start, stop)),
                                "bbox": [xs[start], ys[0], xs[stop], divider]}
    return {"method": METHOD, "matrix": matrix, "rect": tuple(area), "title": title,
            "body_rect": (xs[0], ys[0], xs[-1], ys[-1]), "native_matrix": grid}


def detect_striped_tables(page):
    if not hasattr(page, "get_drawings"):
        return []
    return [result for grid in _grids(page) if (result := _read_grid(page, *grid))]


def recover_striped_tables(parsed, doc):
    """Replace only fragments entirely inside a verified table; retain originals for audit."""
    import fitz

    blocks = parsed.get("blocks") or []
    pages = {b.get("page_no") for b in blocks if b.get("type") == "table"
             and (b.get("metadata") or {}).get("table_method") in ("ruled", "local-model", METHOD)}
    recovered = {}
    for page_no in pages:
        if not page_no or not 1 <= page_no <= len(doc):
            continue
        page = doc[page_no - 1]
        for result in detect_striped_tables(page):
            matrix, grid = result["matrix"], result["native_matrix"]
            title, bbox = result["title"], list(result["rect"])
            area = fitz.Rect(bbox)
            comparison = "\n".join(cell["text"] for cell in grid["cells"])
            routed = [b for b in blocks if b.get("page_no") == page_no
                      and (b.get("metadata") or {}).get("table_method") == METHOD
                      and b["metadata"].get("bbox") == bbox]
            if routed:
                for block in routed:
                    if block.get("id") and block.get("table") == matrix and block.get("text") == title:
                        block["metadata"]["native_matrix"] = grid
                        recovered[block["id"]] = comparison
                continue
            fragments = []
            for b in blocks:
                if b.get("page_no") != page_no:
                    continue
                meta = b.get("metadata") or {}
                if not meta.get("bbox"):
                    break
                box = fitz.Rect(meta["bbox"])
                if not area.intersects(box):
                    continue
                if not area.contains(box) or meta.get("bboxes") or meta.get("page_range"):
                    break
                fragments.append(b)
            else:
                tables = [b for b in fragments if b["type"] == "table"]
                if not tables or not tables[0].get("id"):
                    continue
                anchor = tables[0]
                if len(fragments) == 1:
                    continue
                notes = list(dict.fromkeys(b["metadata"]["table_footnote"] for b in tables
                                           if b["metadata"].get("table_footnote")))
                if len(notes) > 1:
                    continue
                replacement = {**anchor, "text": title, "table": matrix, "metadata": {
                    "bbox": bbox, "content_type": "table", "table_caption": title,
                    "table_footnote": notes[0] if notes else "",
                    "table_method": METHOD, "native_matrix": grid,
                    "original_blocks": fragments, "block_id": anchor["id"],
                }}
                recovered[anchor["id"]] = comparison
                removed = {id(b) for b in fragments}
                blocks = [replacement if b is anchor else b for b in blocks if b is anchor or id(b) not in removed]
    if recovered:
        parsed["blocks"] = blocks
    return recovered
