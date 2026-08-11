"""Temporary E2E verification for the v2 rechunk of doc_979181840d18."""
import sys
import sqlite3

sys.stdout.reconfigure(encoding="utf-8")
conn = sqlite3.connect(r"backend\data\sqlite\rag_lite.db")

rows = conn.execute(
    "SELECT chunk_index, section_title, content FROM chunks "
    "WHERE doc_id = ? AND page_no = 3 ORDER BY chunk_index",
    ("doc_979181840d18",),
).fetchall()
print("page-3 chunks:", len(rows))
for idx, section, content in rows[:8]:
    print(f"#{idx} [{section}] len={len(content)}")
    print("  " + content[:150].replace("\n", " "))

spaced = conn.execute(
    "SELECT COUNT(*) FROM chunks WHERE doc_id = ? AND content LIKE '%2 0 2%'",
    ("doc_979181840d18",),
).fetchone()[0]
total = conn.execute(
    "SELECT COUNT(*) FROM chunks WHERE doc_id = ?", ("doc_979181840d18",)
).fetchone()[0]
sections = conn.execute(
    "SELECT section_title, COUNT(*) FROM chunks WHERE doc_id = ? "
    "GROUP BY section_title ORDER BY 2 DESC LIMIT 12",
    ("doc_979181840d18",),
).fetchall()
lengths = [r[0] for r in conn.execute(
    "SELECT length(content) FROM chunks WHERE doc_id = ?", ("doc_979181840d18",)
)]
lengths.sort()
print(f"\ntotal={total} spaced-digit leftovers={spaced}")
print(f"len p10/p50/p90: {lengths[len(lengths)//10]} / {lengths[len(lengths)//2]} / {lengths[len(lengths)*9//10]}")
print("top sections:")
for section, count in sections:
    print(f"  {count:4d}  {section}")
