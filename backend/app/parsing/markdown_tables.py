"""Recognize embedded pipe tables before quality checks and chunking."""
import re
from typing import Any

_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")


def split_markdown_tables(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a plain text/markdown block if it embeds GFM pipe tables."""
    raw_text = str(block.get("text") or "")
    if "|" not in raw_text or "\n" not in raw_text:
        return [block]
    lines = raw_text.splitlines()
    out: list[dict[str, Any]] = []
    prose: list[str] = []
    idx = 0
    found_table = False

    def flush_prose() -> None:
        if not prose:
            return
        joined = "\n".join(prose).strip()
        if joined:
            out.append({**block, "id": f"{block.get('id') or 'block'}_prose_{len(out) + 1}",
                        "type": block.get("type") or "text", "text": joined,
                        "metadata": dict(block.get("metadata") or {})})
        prose.clear()

    def parse_row(line: str) -> list[str]:
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|") and not stripped.endswith(r"\|"):
            stripped = stripped[:-1]
        return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", stripped)]

    while idx < len(lines):
        if (
            idx + 1 < len(lines)
            and "|" in lines[idx]
            and _MD_TABLE_SEP_RE.match(lines[idx + 1])
        ):
            header_cells = parse_row(lines[idx])
            if len(header_cells) >= 2:
                matrix = [header_cells]
                j = idx + 2
                while j < len(lines) and "|" in lines[j] and lines[j].strip():
                    row_cells = parse_row(lines[j])
                    if len(row_cells) < 2:
                        break
                    matrix.append(row_cells)
                    j += 1
                if len(matrix) >= 2:
                    flush_prose()
                    found_table = True
                    out.append(
                        {
                            "id": f"{block.get('id') or 'block'}_mdtbl_{len(out) + 1}",
                            "type": "table",
                            "page_no": block.get("page_no") or 1,
                            "section_title": block.get("section_title") or "",
                            "text": "",
                            "table": matrix,
                            "metadata": {**(block.get("metadata") or {}), "content_type": "table"},
                        }
                    )
                    idx = j
                    continue
        prose.append(lines[idx])
        idx += 1

    if not found_table:
        return [block]
    flush_prose()
    return out

