# 字典镜像导入：nlp_lexicon_terms ← CSV
# 用法：.venv/Scripts/python.exe scripts/import_dict_terms.py <csv路径>
# CSV 列：code,term,synonyms(分号分隔),category(disease|symptom|procedure|drug|lab|exam|treatment),icd_category,is_core(0/1)
# 幂等：term+category 相同则更新 code/synonyms。
import csv
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.database import Database
from app.services.dict_matcher import DictMatcher


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    csv_path = Path(sys.argv[1])
    if not csv_path.exists():
        print(f"文件不存在: {csv_path}")
        sys.exit(1)

    db = Database(Path(__file__).resolve().parents[1] / "data" / "sqlite" / "zoe_cdss_knowledge.db")
    matcher = DictMatcher(db)
    inserted = updated = skipped = 0
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db.connect() as conn, open(csv_path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            term = (row.get("term") or "").strip()
            category = (row.get("category") or "").strip()
            if not term or not category:
                skipped += 1
                continue
            code = (row.get("code") or "").strip()
            synonyms = [s.strip() for s in (row.get("synonyms") or "").split(";") if s.strip()]
            icd = (row.get("icd_category") or "").strip()
            is_core = 1 if (row.get("is_core") or "0").strip() in ("1", "true", "True") else 0
            existing = conn.execute(
                "SELECT id FROM nlp_lexicon_terms WHERE term = ? AND category = ?", (term, category)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE nlp_lexicon_terms SET code = ?, synonyms_json = ?, icd_category = ?, is_core = ?, updated_at = ? WHERE id = ?",
                    (code, json.dumps(synonyms, ensure_ascii=False), icd, is_core, now, existing["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, icd_category, is_core, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"term_{int(time.time()*1000)}_{inserted}", code, term,
                     json.dumps(synonyms, ensure_ascii=False), category, icd, is_core, now, now),
                )
                inserted += 1
    total = inserted + updated
    print(f"导入完成: 新增 {inserted}, 更新 {updated}, 跳过 {skipped}")
    if total:
        started = time.perf_counter()
        # 强制重建自动机并报告规模
        matcher._ensure_built()
        print(f"AC 自动机重建: {time.perf_counter()-started:.2f}s（词条 {len(matcher._terms)}）")


if __name__ == "__main__":
    main()
