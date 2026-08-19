import sqlite3, datetime

c = sqlite3.connect("e:/work/zoe-cdss-knowledge/backend/data/sqlite/zoe_cdss_knowledge.db")
c.row_factory = sqlite3.Row
rows = c.execute(
    "SELECT status, message, progress, created_at, updated_at "
    "FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT 15"
).fetchall()
print("== recent jobs ==")
for r in rows:
    try:
        t0 = datetime.datetime.fromisoformat(r["created_at"].replace("Z", ""))
        t1 = datetime.datetime.fromisoformat(r["updated_at"].replace("Z", ""))
        dur = (t1 - t0).total_seconds()
    except Exception:
        dur = -1
    print(f"{r['status']:>10} dur={dur:7.0f}s prog={r['progress']} msg={str(r['message'])[:60]}")

print("\n== llm logs in server.log (provider_ms distribution) ==")
import re
ms = []
try:
    with open("e:/work/zoe-cdss-knowledge/backend/server.log", encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = re.search(r"provider_ms=(\d+)", line)
            if m:
                ms.append(int(m.group(1)))
except FileNotFoundError:
    pass
if ms:
    ms.sort()
    n = len(ms)
    print(f"n={n} p50={ms[n//2]} p90={ms[int(n*0.9)]} p99={ms[int(n*0.99)]} max={ms[-1]}")
else:
    print("no provider_ms entries found")
