# -*- coding: utf-8 -*-
"""图谱模板体检（只读）：哪些类没有必填属性 —— 那就是"内容维度"永远 N/A 的类。

用法：
    python scripts/audit_graph_templates.py            # 控制台表格
    python scripts/audit_graph_templates.py --csv out.csv
"""
import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.services.knowledge_center_service import KnowledgeCenterService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="", help="导出 CSV 路径")
    args = parser.parse_args()

    settings = get_settings()
    service = KnowledgeCenterService(get_db(), settings, run_schema=False)
    rows: list[dict[str, str]] = []

    with service.db.connect() as conn:
        templates = conn.execute(
            "SELECT id, name, payload_json FROM knowledge_templates "
            "WHERE template_type = 'graph' ORDER BY name"
        ).fetchall()
        for tpl in templates:
            payload = service.db.json_loads(tpl["payload_json"], {}) or {}
            closure = service._expand_graph_template_closure(payload)
            classes = closure.get("node_classes") or closure.get("nodeClasses") or []
            expected = service._class_expected_props(classes)
            for cls in classes:
                code = str(cls.get("classCode") or cls.get("code") or "")
                props = [str(p.get("code") or p.get("id") or "") for p in (cls.get("properties") or [])]
                required = expected.get(code, [])
                rows.append({
                    "模板": tpl["name"],
                    "类": code,
                    "声明属性数": str(len(props)),
                    "必填属性数": str(len(required)),
                    "必填属性": ",".join(required),
                    "内容维度": "适用" if required else "N/A",
                })

    header = ["模板", "类", "声明属性数", "必填属性数", "必填属性", "内容维度"]
    print(f"{'模板':<16}{'类':<18}{'属性':>4}{'必填':>5}  内容维度   必填属性")
    print("-" * 96)
    for r in rows:
        print(f"{r['模板'][:15]:<16}{r['类'][:17]:<18}{r['声明属性数']:>4}{r['必填属性数']:>5}  "
              f"{r['内容维度']:<9}{r['必填属性'][:40]}")

    missing = [r for r in rows if r["内容维度"] == "N/A"]
    print(f"\n共 {len(rows)} 个类，其中 {len(missing)} 个没有必填属性（内容维度 N/A）：")
    for r in missing:
        print(f"  - {r['模板']} / {r['类']}（声明属性：{r['声明属性数']}）")

    if args.csv:
        path = Path(args.csv)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nCSV: {path}")


if __name__ == "__main__":
    main()
