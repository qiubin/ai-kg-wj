"""Native PDF prose in geometric reading order, with table and image regions excluded."""
from app.parsing.base import normalize_noise
from app.parsing.table_rec import _visual_rows, _row_text


def _restore_inline_glyphs(rows):
    """Reinsert detached spans only when their ink fits a unique two-sided gap.

    A displaced baseline can put a subscript, exponent or font change on a
    separate row even though the surrounding spans share a baseline. Require
    both neighbours in the same native row and reject overlapping candidates.
    """
    from collections import defaultdict

    gaps = defaultdict(list)
    for idx, row in enumerate(rows):
        for pos, (right, (left, _)) in enumerate(zip(row["part_ends"], row["parts"][1:])):
            if 1 < left - right < 12:
                gaps[round(right)].append((idx, pos, right, left))
    matches = defaultdict(list)
    for idx, row in enumerate(rows):
        if len(row["parts"]) != 1 or row["x1"] - row["x0"] > 12:
            continue
        options = []
        x = round(row["x0"])
        for key in (x-1, x, x+1):
            for target, pos, right, left in gaps.get(key, ()):
                base = rows[target]
                # A closing full-width bracket has blank left side bearing.
                # Accept a slight overlap only with that punctuation.
                closing = base["parts"][pos+1][1].startswith(("）", "】"))
                tolerance = 1.6 if closing else 1
                if abs(row["x0"] - right) > 1 or not -tolerance <= left - row["x1"] <= 1:
                    continue
                overlap = min(row["y1"], base["y1"]) - max(row["y0"], base["y0"])
                if overlap >= .5 * (row["y1"] - row["y0"]):
                    options.append((target, pos))
        if len(options) == 1:
            matches[options[0]].append(idx)
    consumed = set()
    for (target, pos), candidates in sorted(matches.items(), reverse=True):
        if len(candidates) == 1:
            idx = candidates[0]
            rows[target]["parts"].insert(pos + 1, rows[idx]["parts"][0])
            rows[target]["part_ends"].insert(pos + 1, rows[idx]["x1"])
            consumed.add(idx)
    return [r for idx, r in enumerate(rows) if idx not in consumed]


def _inline_fragments(rows, order):
    """Within a column, restore runs split by a raised reference or font change."""
    from statistics import median

    result = []
    band = []

    def flush():
        # A genuine gutter or overlapping ink is not a continuous text line.
        run = None
        for row in sorted(band, key=lambda r: r["x0"]):
            gap = row["x0"] - run["x1"] if run else None
            if run and -0.4 <= gap <= 6:
                run["parts"].extend(row["parts"])
                run["y0"] = min(row["y0"], run["y0"])
                run["y1"] = max(row["y1"], run["y1"])
                run["x1"] = row["x1"]
            else:
                run = {**row, "parts": list(row["parts"])}
                result.append(run)
        band.clear()

    for row in rows:
        if band:
            height = median(r["y1"]-r["y0"] for r in [*band, row])
            if (order(row)[:-2] != order(band[0])[:-2]
                    or row["y0"] - band[0]["y0"] > height*.55
                    or min(row["y1"], *(r["y1"] for r in band)) < row["y0"]+height*.1):
                flush()
        band.append(row)
    flush()
    return result


def native_reading_blocks(page, tables):
    import fitz

    rows = _visual_rows(page, retain_part_ends=True)
    if len(rows) < 5:
        return []
    text = "".join(_row_text(row) for row in rows)
    if text.count("\ufffd") / max(1, len(text)) > .01:
        return []
    table_regions = [fitz.Rect(box) for box in tables]
    regions = list(table_regions)
    regions.extend(fitz.Rect(info["bbox"]) for info in page.get_image_info())
    selected = []
    for row in rows:
        rect = fitz.Rect(row["x0"], row["y0"], row["x1"], row["y1"])
        if any((rect & region).get_area() > 0 for region in regions):
            continue
        selected.append(row)
    selected = _restore_inline_glyphs(selected)
    mid = page.rect.width / 2
    left = sum(row["x1"] < mid + 5 for row in selected)
    right = sum(row["x0"] > mid - 5 for row in selected)
    # Removing a tall table can leave only one or two prose lines in a
    # column. Two side-by-side table boxes still establish the gutter.
    parallel = any(
        a.x1 < mid < b.x0 and min(a.width, b.width) > page.rect.width * .25
        and min(a.y1, b.y1) - max(a.y0, b.y0) >= min(a.height, b.height) * .7
        for a in table_regions for b in table_regions
    )
    two_columns = (((left >= 5 and right >= 5) or (parallel and left > 0 and right > 0))
                   and (left + right) >= len(selected) * .7)
    # Full-width titles interrupt the two-column flow. Each band is read
    # down the left column before continuing down the right column.
    wide = [r for r in selected if r["x0"] < mid - 5 and r["x1"] > mid + 5]
    barriers = sorted({r["y0"] for r in wide} |
                      {region.y1 for region in regions if region.x0 < mid - 5 and region.x1 > mid + 5})
    def order(row):
        if not two_columns:
            return row["y0"], row["x0"]
        band = sum(y < row["y0"] for y in barriers)
        col = 1 if row["x0"] > mid - 5 else 0
        return band, col, row["y0"], row["x0"]
    selected.sort(key=order)
    selected = _inline_fragments(selected, order)
    return [{"id": f"native_{page.number + 1}_{index}", "type": "text",
             "page_no": page.number + 1, "text": normalize_noise(_row_text(row)),
             "metadata": {"bbox": [row["x0"],row["y0"],row["x1"],row["y1"]],
                          "native_prose": True}}
            for index, row in enumerate(selected)]
