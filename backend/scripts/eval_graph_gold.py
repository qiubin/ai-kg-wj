# -*- coding: utf-8 -*-
"""图谱抽取 gold 标注集评测：Precision / Recall / F1。

用法：
    python scripts/eval_graph_gold.py <gold_json路径> [gold_json路径2 ...]

gold 文件格式见 scripts/graph_gold_example.json：
    {"doc_id": "...", "nodes": [{"label","name"}],
     "relationships": [{"start","type","end"}]}

对比口径为库内 active 数据（与业务同步口径一致）。
节点同时给出严格匹配（label+name）与宽松匹配（仅 name）两组指标；
关系给出严格三元组与宽松端点对两组指标。
"""
import json
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "sqlite" / "zoe_cdss_knowledge.db"


def norm(value) -> str:
    return "".join(str(value or "").split())


def prf(tp: int, fp: int, fn: int) -> dict:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3)}


def load_active(doc_id: str) -> tuple[set, set, set, set]:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    nodes = conn.execute(
        "SELECT label, name FROM kg_nodes WHERE doc_id = ? AND status = 'active'", (doc_id,)
    ).fetchall()
    rels = conn.execute(
        "SELECT start_node_name, relation_type, end_node_name FROM kg_relationships "
        "WHERE doc_id = ? AND status = 'active'", (doc_id,)
    ).fetchall()
    conn.close()
    node_strict = {(norm(r["label"]), norm(r["name"])) for r in nodes}
    node_name = {norm(r["name"]) for r in nodes}
    rel_strict = {(norm(r["start_node_name"]), norm(r["relation_type"]), norm(r["end_node_name"])) for r in rels}
    rel_pair = {(norm(r["start_node_name"]), norm(r["end_node_name"])) for r in rels}
    return node_strict, node_name, rel_strict, rel_pair


def evaluate(gold_path: Path) -> dict:
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    doc_id = gold["doc_id"]
    gold_nodes_strict = {(norm(n.get("label")), norm(n.get("name"))) for n in gold.get("nodes", [])}
    gold_node_names = {norm(n.get("name")) for n in gold.get("nodes", [])}
    gold_rels_strict = {
        (norm(r.get("start")), norm(r.get("type")), norm(r.get("end")))
        for r in gold.get("relationships", [])
    }
    gold_rel_pairs = {(norm(r.get("start")), norm(r.get("end"))) for r in gold.get("relationships", [])}

    node_strict, node_name, rel_strict, rel_pair = load_active(doc_id)

    return {
        "doc_id": doc_id,
        "node_strict": prf(len(gold_nodes_strict & node_strict),
                           len(node_strict - gold_nodes_strict),
                           len(gold_nodes_strict - node_strict)),
        "node_name_only": prf(len(gold_node_names & node_name),
                              len(node_name - gold_node_names),
                              len(gold_node_names - node_name)),
        "relation_strict": prf(len(gold_rels_strict & rel_strict),
                               len(rel_strict - gold_rels_strict),
                               len(gold_rels_strict - rel_strict)),
        "relation_pair_only": prf(len(gold_rel_pairs & rel_pair),
                                  len(rel_pair - gold_rel_pairs),
                                  len(gold_rel_pairs - rel_pair)),
        "counts": {"gold_nodes": len(gold_nodes_strict), "gold_relations": len(gold_rels_strict),
                   "active_nodes": len(node_strict), "active_relations": len(rel_strict)},
    }


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for path_str in sys.argv[1:]:
        path = Path(path_str)
        if not path.exists():
            print(f"[跳过] 文件不存在: {path}")
            continue
        report = evaluate(path)
        print(f"== {path.name} (doc={report['doc_id']}) ==")
        print(f"  数量: gold 节点 {report['counts']['gold_nodes']} / 关系 {report['counts']['gold_relations']}，"
              f"库内 active 节点 {report['counts']['active_nodes']} / 关系 {report['counts']['active_relations']}")
        for key in ("node_strict", "node_name_only", "relation_strict", "relation_pair_only"):
            m = report[key]
            print(f"  {key:<20} P={m['precision']:.3f} R={m['recall']:.3f} F1={m['f1']:.3f}")


if __name__ == "__main__":
    main()
