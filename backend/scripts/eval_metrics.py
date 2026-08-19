"""Extraction quality baseline metrics.

Computes operational metrics from jobs/artefacts (run periodically to track
improvement):
- job success rate & duration percentiles (recent N days)
- knowledge items / graph nodes & relationships produced
- entity skip rate (per-document partial success)

Precision/Recall/F1 against a fixed labelled set is not computable here —
provide a gold file (JSON lines of expected items/nodes) and use
`gold_metrics()` below as the harness.
"""

import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402
from app.db.database import Database  # noqa: E402


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(len(ordered) * p)))
    return ordered[index]


def main(days: int = 7) -> None:
    db = Database(get_settings().sqlite_path)
    cutoff = time.time() - days * 86400
    with db.connect() as conn:
        jobs = [dict(r) for r in conn.execute(
            "SELECT status, message, created_at, updated_at FROM knowledge_extraction_jobs "
            "ORDER BY created_at DESC"
        ).fetchall()]
        jobs = [j for j in jobs if _to_epoch(j["created_at"]) >= cutoff]

        total = len(jobs)
        ok = sum(1 for j in jobs if j["status"] == "success")
        failed = sum(1 for j in jobs if j["status"] == "failed")
        durations = []
        for j in jobs:
            start = _to_epoch(j["created_at"])
            end = _to_epoch(j["updated_at"])
            if end >= start:
                durations.append(end - start)

        nodes = conn.execute(
            "SELECT COUNT(*) FROM kg_nodes WHERE status='pending'"
        ).fetchone()[0]
        active_nodes = conn.execute(
            "SELECT COUNT(*) FROM kg_nodes WHERE status='active'"
        ).fetchone()[0]
        rels = conn.execute(
            "SELECT COUNT(*) FROM kg_relationships WHERE status='pending'"
        ).fetchone()[0]
        active_rels = conn.execute(
            "SELECT COUNT(*) FROM kg_relationships WHERE status='active'"
        ).fetchone()[0]
        ki_stats = conn.execute(
            "SELECT COUNT(*), AVG(quality_score), "
            "SUM(CASE WHEN quality_score < 0.6 THEN 1 ELSE 0 END) "
            "FROM knowledge_items"
        ).fetchone()
        items = ki_stats[0]
        avg_quality = ki_stats[1] or 0.0
        low_quality = ki_stats[2] or 0

    print(f"=== 抽取评测基线（最近 {days} 天）===")
    print(f"任务总数: {total} | 成功: {ok} ({ok / max(total, 1):.0%}) | 失败: {failed}")
    if durations:
        print(f"任务耗时: P50={percentile(durations, 0.5):.0f}s P95={percentile(durations, 0.95):.0f}s "
              f"P99={percentile(durations, 0.99):.0f}s")
    print(f"知识条目: 总数={items} (平均质量分={avg_quality:.1%}, 低质量<60%={low_quality})")
    print(f"图谱节点: pending={nodes} active={active_nodes}")
    print(f"图谱关系: pending={rels} active={active_rels}")
    print()
    print("说明: Precision/Recall/F1 需固定标注集 (gold set)，见 gold_metrics()。")


def gold_metrics(gold_path: str, predictions: list[dict]) -> dict:
    """Harness for labelled-set evaluation.

    gold_path: JSON lines, each line an expected item:
      {"type": "item"|"node"|"rel", "key": "...", ...}
    predictions: extracted items/nodes/rels (same shape).
    Returns per-type Precision/Recall/F1.
    """
    gold = [json.loads(line) for line in Path(gold_path).read_text(encoding="utf-8").splitlines() if line.strip()]
    gold_keys = Counter((g["type"], g["key"]) for g in gold)
    pred_keys = Counter((p["type"], p["key"]) for p in predictions)
    result = {}
    for kind in ("item", "node", "rel"):
        g = sum(1 for (t, _), n in gold_keys.items() if t == kind for _ in range(n))
        p = sum(1 for (t, _), n in pred_keys.items() if t == kind for _ in range(n))
        tp = sum(min(n, pred_keys.get((kind, k), 0)) for (t, k), n in gold_keys.items() if t == kind)
        precision = tp / p if p else 0.0
        recall = tp / g if g else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        result[kind] = {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3)}
    return result


def _to_epoch(iso: str) -> float:
    try:
        return time.mktime(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0


if __name__ == "__main__":
    main()
