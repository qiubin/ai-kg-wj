"""Native PDF prose in geometric reading order, with table and image regions excluded."""
from app.parsing.base import normalize_noise
from app.parsing.table_rec import _visual_rows, _row_text


def native_reading_blocks(page, tables):
    import fitz

    rows = _visual_rows(page)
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
    return [{"id": f"native_{page.number + 1}_{index}", "type": "text",
             "page_no": page.number + 1, "text": normalize_noise(_row_text(row)),
             "metadata": {"bbox": [row["x0"],row["y0"],row["x1"],row["y1"]],
                          "native_prose": True}}
            for index, row in enumerate(selected)]
