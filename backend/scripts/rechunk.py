"""One-shot migration: rebuild chunks for every parsed document with the
current chunker (CHUNKER_VERSION 2 — noise cleaning, running header/footer
removal, inline heading repair, semantic block merging).

Parse artifacts (parsed_dir/*.json) are reused; no document is re-parsed.
Usage (from backend/): python scripts/rechunk.py [doc_id ...]
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.services.chunk_service import ChunkService  # noqa: E402
from app.services.document_service import DocumentService  # noqa: E402


def main(doc_ids: list[str]) -> None:
    settings = get_settings()
    db = get_db()
    document_service = DocumentService(db, settings)
    chunker = ChunkService(settings)

    with db.connect() as conn:
        rows = conn.execute(
            "SELECT d.id, d.title, d.parsed_path, COUNT(c.id) AS old_chunks "
            "FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id "
            + ("WHERE d.id IN (%s)" % ",".join("?" * len(doc_ids)) if doc_ids else "")
            + " GROUP BY d.id ORDER BY d.created_at",
            tuple(doc_ids),
        ).fetchall()

    print(f"documents to rechunk: {len(rows)}")
    for row in rows:
        doc = dict(row)
        parsed_path = DocumentService._resolve_path(doc.get("parsed_path"))
        if not parsed_path.exists():
            fallback = settings.parsed_dir / f"{doc['id']}.json"
            parsed_path = fallback if fallback.exists() else parsed_path
        if not parsed_path.exists():
            print(f"  skip {doc['id']} ({doc['title']}): parse artifact missing")
            continue
        try:
            parsed = json.loads(parsed_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"  skip {doc['id']} ({doc['title']}): unreadable artifact ({exc})")
            continue
        started = time.perf_counter()
        drafts = chunker.build_chunks(parsed, doc_title=doc["title"])
        count = document_service.store_chunks(
            doc["id"], doc["title"], drafts, parsed.get("quality")
        )
        print(
            f"  {doc['id']} ({doc['title']}): {doc['old_chunks']} -> {count} chunks "
            f"in {time.perf_counter() - started:.1f}s"
        )


if __name__ == "__main__":
    main(sys.argv[1:])
