"""Separate a framed flowchart accidentally included in a PDF table region."""
from __future__ import annotations

from collections import Counter
import re

from app.parsing.vector_graph import arrow_head, trace_edges, bind_labels
from app.parsing.cell_evidence import recover_native_matrix
from app.parsing.table_rec import extract_pdf_vector_tokens


_FIGURE = re.compile(r"^(?:图|Fig(?:ure)?\.?)\s*\d+.*(?:流程|算法|路径|flow\s*chart|algorithm)", re.I)
_NOTE = re.compile(r"^(?:注[：:]|Note:)", re.I)


def _compact(text):
    return "".join(str(text).split())


def _split_framed_figure(page, block):
    import fitz

    rows = block.get("table") or []
    meta = block["metadata"]
    if not meta.get("bbox") or meta.get("bboxes") or meta.get("page_range") or not block.get("id"):
        return None
    if not any(_FIGURE.match(_compact(cell)) for row in rows for cell in row):
        return None
    # Require a standalone footnote already present in the recognized matrix.
    # Neither a figure reference in a cell nor a whitespace gap is a boundary.
    notes = [(i, _compact(cell)) for i, row in enumerate(rows) for cell in row
             if _NOTE.match(_compact(cell))]
    if not notes:
        return None
    index, note = notes[0]
    if index < 3 or any(_compact(c) not in ("", note) for c in rows[index]):
        return None
    rect = fitz.Rect(meta["bbox"])
    frames = []
    for drawing in page.get_drawings():
        items = drawing.get("items") or []
        if drawing.get("type") != "s" or len(items) != 1 or items[0][0] != "re":
            continue
        frame = fitz.Rect(items[0][1])
        if not (rect.y0 < frame.y0 < frame.y1 <= rect.y1 and frame.intersects(rect)):
            continue
        text = page.get_text("text", clip=frame, sort=True).strip()
        if any(_FIGURE.match(_compact(line)) for line in text.splitlines()):
            frames.append((frame, text))
    if len(frames) != 1:
        return None
    frame, text = frames[0]
    # Do not discard any text outside the frame in the original lower region.
    tail = fitz.Rect(rect.x0, frame.y0, rect.x1, rect.y1)
    if any(not frame.contains(fitz.Rect(w[:4])) for w in page.get_text("words", clip=tail)):
        return None
    top = fitz.Rect(rect.x0, rect.y0, rect.x1, frame.y0)
    if any(top.intersects(fitz.Rect(image["bbox"])) for image in page.get_image_info()):
        return None
    tokens = extract_pdf_vector_tokens(page, top, int(top.width + 1), int(top.height + 1), dpi=72)
    if not tokens or _compact(tokens[-1][1]) != note:
        return None
    candidate = {**block, "table": rows[:index], "metadata": {**meta, "table_footnote": tokens[-1][1]}}
    grid = recover_native_matrix(candidate, tokens, block["page_no"], (top.x0, top.y0))
    if not grid or grid["method"] != "native_anchored_rows":
        return None
    meta.update(original_bbox=meta["bbox"], original_table=rows, bbox=list(top),
                table_footnote=tokens[-1][1], native_matrix={k: v for k, v in grid.items() if k != "table"})
    block["table"] = grid["table"]
    return {
        "id": f"{block['id']}_diagram", "type": "text", "text": text,
        "page_no": block["page_no"], "section_title": block.get("section_title", ""),
        "metadata": {"bbox": list(frame), "isolated_diagram": True, "suspected_diagram": True,
                     "source_table_id": block["id"], "needs_review": True},
    }


def separate_framed_figures(parsed, doc):
    blocks = []
    for block in parsed.get("blocks") or []:
        blocks.append(block)
        page_no = block.get("page_no")
        if block.get("type") != "table" or not block.get("metadata") or not page_no or not 1 <= page_no <= len(doc):
            continue
        figure = _split_framed_figure(doc[page_no - 1], block)
        if figure:
            blocks.append(figure)
    if len(blocks) != len(parsed.get("blocks") or []):
        for order, block in enumerate(blocks, 1):
            block["order"] = order
        parsed["blocks"] = blocks


def _node_evidence(page, area, caption_top):
    """Retain raw node and arrow positions even when the connections are ambiguous."""
    import fitz

    nodes, heads, strokes = [], [], []
    unsupported = []
    for draw in page.get_drawings():
        box, items = draw["rect"], draw["items"]
        if not area.contains(box) or box.y1 > caption_top:
            continue
        if len(items) == 1 and items[0][0] == "re" and box.width > 12 and box.height > 8:
            text = page.get_text("text", clip=box + (-1, -1, 1, 1)).strip()
            if text and not _FIGURE.match(_compact(text)):
                nodes.append({"bbox": list(box), "text": text})
        elif draw["type"] == "f" and (head := arrow_head(items)):
            heads.append(head)
        elif draw["type"] == "s" and all(i[0] == "l" for i in items):
            strokes.extend((tuple(i[1]), tuple(i[2])) for i in items)
        else:
            unsupported.append(box)
    tips = [list(p) for p, _ in heads]
    if len(nodes) < 3 or len(tips) < 2:
        return None
    nodes.sort(key=lambda n: (round(n["bbox"][1]), n["bbox"][0]))
    if any(fitz.Rect(n["bbox"]).intersects(fitz.Rect(other["bbox"]))
           for i, n in enumerate(nodes) for other in nodes[:i]):
        return None
    evidence = {"nodes": nodes, "arrow_tips": tips, "relationships_verified": False}
    supported = not any(b.y1 >= nodes[0]["bbox"][1] and b.y0 <= max(n["bbox"][3] for n in nodes)
                        for b in unsupported)
    edges = trace_edges(nodes, strokes, heads) if supported else None
    if edges and bind_labels(page, area, nodes, edges):
        bottom = max(n["bbox"][3] for n in nodes)
        notes = sorted((b for b in page.get_text("blocks", clip=area)
                        if b[6] == 0 and bottom <= b[1] < caption_top), key=lambda b: (b[1], b[0]))
        evidence.update(edges=edges, relationships_verified=True,
                        notes="".join(b[4] for b in notes).strip())
    return evidence


def add_diagram_evidence(parsed, doc):
    """Expand a false table detection only when bounded by a figure caption and node boxes."""
    import fitz

    blocks = parsed.get("blocks") or []
    for block in blocks:
        meta = block.get("metadata") or {}
        if not meta.get("suspected_diagram") or not meta.get("bbox") or meta.get("bboxes"):
            continue
        page_no = block.get("page_no")
        if not page_no or not 1 <= page_no <= len(doc):
            continue
        page = doc[page_no-1]
        region = fitz.Rect(meta["bbox"])
        isolated = meta.get("isolated_diagram")
        captions = [b for b in page.get_text("blocks") if b[6] == 0 and _FIGURE.match(_compact(b[4]))
                    and region.x0 < b[2] and b[0] < region.x1 and region.y0 <= b[1] <= region.y1+90]
        if len(captions) != 1:
            continue
        caption = captions[0]
        if isolated:
            area = region
        else:
            if block.get("text") != "表格" or caption[1] < region.y1:
                continue
            above = [b["metadata"]["bbox"][3] for b in blocks if b.get("page_no") == page_no
                     and b.get("type") == "table" and (b.get("metadata") or {}).get("bbox")
                     and b["metadata"]["bbox"][3] < region.y0]
            if not above:
                continue
            area = fitz.Rect(page.rect.x0, max(above), page.rect.x1, caption[3]+1)
        graph = _node_evidence(page, area, caption[1])
        if not graph:
            continue
        if not isolated:
            nodes = [fitz.Rect(n["bbox"]) for n in graph["nodes"]]
            if (not any(r.intersects(region) for r in nodes)
                    or any(r.y1 > caption[1] for r in nodes)
                    or any(area.intersects(fitz.Rect(i["bbox"])) for i in page.get_image_info())):
                continue
            area.y0 = min(r.y0 for r in nodes) - 1
            if not area.contains(region):
                continue
            text = page.get_text("text", clip=area, sort=True).strip()
            if Counter(_compact("".join(n["text"] for n in graph["nodes"]))) - Counter(_compact(text)):
                continue
            meta.update(original_bbox=meta["bbox"], original_table=block.pop("table"),
                        bbox=list(area), isolated_diagram=True, needs_review=True, content_type="text")
            block.update(type="text", text=text)
        graph["caption"] = caption[4].strip()
        meta["diagram_evidence"] = graph
