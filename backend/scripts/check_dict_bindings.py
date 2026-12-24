"""类 → 字典绑定对账（只读，不改库）。

用途：把 ``dict_bindings`` 表与"迁移前的代码常量口径"逐一比对，确认搬家
过程中没有改变任何行为；同时打印每个类能不能真挂上码（镜像表里有没有对应
category 的词条）。

用法::

    cd backend
    python scripts/check_dict_bindings.py
    python scripts/check_dict_bindings.py --db data/sqlite/xxx.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.db.database import Database, get_db  # noqa: E402
from app.services import dict_bindings  # noqa: E402
from app.services.dict_identity import dict_identity_for  # noqa: E402

# ── 迁移前口径快照（dict_matcher.LABEL_TO_CATEGORY，19 条）──────────────
LEGACY_LABEL_TO_CATEGORY: dict[str, str] = {
    "Disease": "disease",
    "Complication": "disease",
    "StandardDiagnosis": "disease",
    "Symptom": "symptom",
    "Drug": "drug",
    "Medication": "drug",
    "LabCheck": "lab",
    "LabItem": "lab",
    "LabBasis": "lab_subitem",
    "LabSubitem": "lab_subitem",
    "ExamBasis": "exam_basis",
    "ExamObservation": "exam_basis",
    "Check": "exam",
    "ExamItem": "exam",
    "Treatment": "treatment",
    "TreatmentItem": "treatment",
    "TcmPrescription": "tcm",
    "Operation": "procedure",
    "Procedure": "procedure",
}

# ── 迁移前口径快照（dict_matcher._load_terms.category_to_label，9 条）──
LEGACY_CATEGORY_TO_LABEL: dict[str, str] = {
    "disease": "StandardDiagnosis",
    "symptom": "Symptom",
    "procedure": "Operation",
    "drug": "Drug",
    "lab": "LabCheck",
    "lab_subitem": "LabBasis",
    "exam": "Check",
    "exam_basis": "ExamBasis",
    "treatment": "Treatment",
}


def _legacy_dict_code(category: str) -> str:
    """迁移前：category 的词条被盖上的 dict_code（无身份 → 空串，不进自动机）。"""
    label = LEGACY_CATEGORY_TO_LABEL.get(category, "")
    identity = dict_identity_for(label) if label else None
    return identity.dict_code if identity else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="类→字典绑定对账（只读）")
    parser.add_argument("--db", default=None, help="sqlite 路径；缺省取 settings.sqlite_path")
    args = parser.parse_args()

    db = Database(Path(args.db)) if args.db else get_db()
    bindings = dict_bindings.load_bindings(db)
    cat_codes = dict_bindings.category_dict_code(db)

    with db.connect() as conn:
        try:
            counts = {
                str(row["category"]): int(row["n"])
                for row in conn.execute(
                    "SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms GROUP BY category"
                )
            }
        except Exception:  # 干净库还没导入字典
            counts = {}
        try:
            graph_classes = [
                str(row["class_code"])
                for row in conn.execute("SELECT class_code FROM kg_node_classes ORDER BY class_code")
            ]
        except Exception:
            graph_classes = []

    print(f"库: {db.path}")
    print(f"绑定行数: {len(bindings)}（内置种子 {len(dict_bindings.BUILTIN_BINDINGS)}）")
    print()

    print("== 每个类的绑定 ==")
    print(f"{'类':24s} {'category':12s} {'dict_code':22s} {'词条数':>7s}  挂码")
    print("-" * 86)
    for code in sorted(bindings):
        b = bindings[code]
        rows = counts.get(b.category, 0)
        if not b.matchable:
            verdict = "不参与匹配（本地字典/未接）"
        elif rows == 0:
            verdict = "词条未导入 → 挂不上码"
        else:
            verdict = "OK"
        print(f"{code:24s} {b.category:12s} {(b.dict_code or '-'):22s} {rows:7d}  {verdict}")
    print()

    print("== category → dict_code ==")
    for category in sorted(cat_codes):
        code = cat_codes[category] or "(不参与匹配)"
        print(f"  {category:12s} → {code:22s} 词条 {counts.get(category, 0)}")
    print()

    diffs: list[str] = []

    print("== 与迁移前口径比对：类 → category ==")
    for label, legacy_category in LEGACY_LABEL_TO_CATEGORY.items():
        actual = bindings[label].category if label in bindings else "<缺行>"
        if actual != legacy_category:
            diffs.append(f"{label}: category {legacy_category} → {actual}")
            print(f"  [差异] {label}: {legacy_category} → {actual}")
    if not diffs:
        print(f"  {len(LEGACY_LABEL_TO_CATEGORY)} 条全部一致")
    print()

    print("== 与迁移前口径比对：category → dict_code ==")
    code_diffs = 0
    for category in sorted(set(cat_codes) | set(LEGACY_CATEGORY_TO_LABEL)):
        legacy = _legacy_dict_code(category)
        actual = cat_codes.get(category, "<缺>")
        if actual != legacy:
            code_diffs += 1
            diffs.append(f"{category}: dict_code {legacy or '空'} → {actual or '空'}")
            print(f"  [差异] {category}: {legacy or '(空)'} → {actual or '(空)'}")
    if not code_diffs:
        print("  全部一致")
    print()

    print("== 图谱模板里有、但没绑定字典的类（缺码属正常，不是缺陷）==")
    unbound = [c for c in graph_classes if c not in bindings]
    print(f"  {len(unbound)} 个: {', '.join(unbound) if unbound else '（无）'}")
    stale = [c for c in bindings if c not in graph_classes]
    if stale:
        print(f"  绑定表里有、图谱模板里没有的类（历史别名，正常）: {', '.join(sorted(stale))}")
    print()

    if diffs:
        print(f"结论: 发现 {len(diffs)} 处与迁移前不一致，需人工确认")
        return 1
    print("结论: 绑定口径与迁移前完全一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
