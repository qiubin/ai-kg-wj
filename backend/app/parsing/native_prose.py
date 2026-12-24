"""Native PDF prose in geometric reading order, with table and image regions excluded."""
from bisect import bisect_left, bisect_right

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


def _split_gutter_rows(rows, mid):
    """Recover a narrow gutter when the PDF grouped both column starts as one row."""
    # Compute page-wide left/right column gutter boundaries so even the very
    # first line of a two-column section (with only 1 nearby paired line) splits.
    left_edges = sorted(r["x1"] for r in rows if r["x1"] <= mid + 2)
    right_edges = sorted(r["x0"] for r in rows if r["x0"] >= mid - 2)
    typical_left_end = left_edges[int(len(left_edges) * 0.8)] if len(left_edges) >= 5 else None
    typical_right_start = right_edges[int(len(right_edges) * 0.2)] if len(right_edges) >= 5 else None

    for row in rows:
        parts, ends = row["parts"], row["part_ends"]
        cuts = [i for i in range(1, len(parts))
                if ends[i-1] < mid < parts[i][0] and parts[i][0] - ends[i-1] > 6]
        if len(cuts) != 1 or row["x0"] > mid * .6 or row["x1"] < mid * 1.4:
            yield row
            continue
        cut = cuts[0]
        gap = parts[cut][0] - ends[cut-1]
        # Demand nearby paired lines ending and starting on these margins.
        # A centred heading, large word space or an isolated citation is not enough.
        height = max(row["y1"] - row["y0"], 1)
        nearby = [r for r in rows if 0 < abs(r["y0"] - row["y0"]) < 6 * height]
        left = [r for r in nearby if r["x1"] <= mid and abs(r["x1"] - ends[cut-1]) <= 7]
        right = [r for r in nearby if r["x0"] >= mid and abs(r["x0"] - parts[cut][0]) <= 7]
        paired = {round(l["y0"]) for l in left for r in right if abs(l["y0"] - r["y0"]) < height * .4}
        page_gutter_match = (
            gap >= 10
            and typical_left_end is not None
            and typical_right_start is not None
            and abs(ends[cut-1] - typical_left_end) <= 8
            and abs(parts[cut][0] - typical_right_start) <= 8
            and len(paired) >= 1
        )
        if len(paired) < 2 and not page_gutter_match:
            yield row
            continue
        yield {**row, "parts": parts[:cut], "part_ends": ends[:cut], "x1": ends[cut-1]}
        yield {**row, "parts": parts[cut:], "part_ends": ends[cut:], "x0": parts[cut][0]}


def _column_start(rows, mid):
    """Find a two-column run below full-width text in top-to-bottom rows."""
    right = [r for r in rows if r["x0"] > mid - 5]
    tops = [r["y0"] for r in right]
    min_width = 2 * mid * .18
    start = None
    pairs = 0
    for left in rows:
        if left["x1"] >= mid + 5:
            continue
        y = left["y0"]
        tolerance = .4 * max(left["y1"] - y, 1)
        for i in range(bisect_left(tops, y - tolerance), bisect_right(tops, y + tolerance)):
            other = right[i]
            if other["x0"] - left["x1"] <= 10:
                continue
            widths = left["x1"] - left["x0"], other["x1"] - other["x0"]
            # A short opening line can mark the start, but only substantial
            # lines on both sides count towards confirming the layout.
            if start is None and min(widths) > 12 and max(widths) > min_width:
                start = min(y, other["y0"])
            if min(widths) > min_width:
                pairs += 1
                if pairs >= 5:
                    return start
                break
    return None


def native_reading_blocks(page, tables, *, source=None):
    import fitz
    from app.parsing.pdf_safety import numeric_marks, review_regions

    marks = numeric_marks(page)
    rows = _visual_rows(page, retain_part_ends=True, marks=marks)
    if source is not None:
        missing = review_regions(page, tables, rows)
        source.update(review_regions=missing, numeric_marks=marks)
        tables = [*tables, *(r["bbox"] for r in missing)]
    if len(rows) < 5:
        return []
    text = "".join(_row_text(row) for row in rows)
    if text.count("\ufffd") / max(1, len(text)) > .01:
        return []
    table_regions = [fitz.Rect(box) for box in tables]
    image_regions = [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
    regions = [*table_regions, *image_regions]
    selected = []
    image_overlay_rows = []
    for row in rows:
        rect = fitz.Rect(row["x0"], row["y0"], row["x1"], row["y1"])
        if any((rect & region).get_area() > 0 for region in table_regions):
            continue
        if any((rect & region).get_area() > 0 for region in image_regions):
            image_overlay_rows.append(row)
            continue
        if rect.y0 > page.rect.height * .85 and "@" in _row_text(row):
            continue
        selected.append(row)
    # Preserve text overlaid on images as isolated review regions whenever
    # native prose will replace this page's engine blocks, so exception notes
    # or callout text placed on background images are never silently dropped.
    if source is not None and selected and image_overlay_rows:
        overlay_groups: list[tuple[Any, list[dict]]] = []
        used_indices: set[int] = set()
        for img_rect in image_regions:
            group_rows = []
            for idx, row in enumerate(image_overlay_rows):
                if idx in used_indices:
                    continue
                row_rect = fitz.Rect(row["x0"], row["y0"], row["x1"], row["y1"])
                if (row_rect & img_rect).get_area() > 0:
                    used_indices.add(idx)
                    group_rows.append(row)
            if group_rows:
                overlay_groups.append((img_rect, group_rows))
        existing_review = list(source.get("review_regions") or [])
        for _, group_rows in overlay_groups:
            group_rows.sort(key=lambda r: (r["y0"], r["x0"]))
            overlay_text = "\n".join(
                normalize_noise(_row_text(r)) for r in group_rows if _row_text(r).strip()
            ).strip()
            if not overlay_text:
                continue
            bbox = [
                min(r["x0"] for r in group_rows),
                min(r["y0"] for r in group_rows),
                max(r["x1"] for r in group_rows),
                max(r["y1"] for r in group_rows),
            ]
            existing_review.append({
                "bbox": bbox,
                "code": "image_overlay_text",
                "caption": "图片区域重叠文字",
                "text": overlay_text,
            })
        source["review_regions"] = existing_review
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
    column_start = _column_start(selected, mid) if left >= 5 and right >= 5 else None
    whole_columns = (
        ((left >= 5 and right >= 5) or (parallel and left > 0 and right > 0))
        and (left + right) >= len(selected) * .7
    )
    two_columns = whole_columns or column_start is not None
    if two_columns:
        selected = list(_split_gutter_rows(selected, mid))
    # Full-width titles interrupt the two-column flow. Each band is read
    # down the left column before continuing down the right column.
    wide = [r for r in selected if r["x0"] < mid - 5 and r["x1"] > mid + 5]
    boundaries = {r["y0"] for r in wide} | {r["y1"] for r in wide}
    boundaries.update(region.y1 for region in regions if region.x0 < mid - 5 and region.x1 > mid + 5)
    # Keep a right-aligned citation with the introduction even on a page
    # dominated by columns. Leave staggered starts on pure column pages alone.
    if column_start is not None and any(r["y1"] <= column_start for r in wide):
        boundaries.add(column_start)
    barriers = sorted(boundaries)

    def order(row):
        if not two_columns:
            return row["y0"], row["x0"]
        band = bisect_right(barriers, row["y0"])
        col = 1 if row["x0"] > mid - 5 else 0
        return band, col, row["y0"], row["x0"]
    selected.sort(key=order)
    selected = _inline_fragments(selected, order)
    return [{"id": f"native_{page.number + 1}_{index}", "type": "text",
             "page_no": page.number + 1, "text": normalize_noise(_row_text(row)),
             "metadata": {"bbox": [row["x0"],row["y0"],row["x1"],row["y1"]],
                          "native_prose": True}}
            for index, row in enumerate(selected)]
