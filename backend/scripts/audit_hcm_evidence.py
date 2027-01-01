"""Read-only source database audit. Print one Markdown row per evidence claim."""
import argparse
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.core.config import Settings
from app.db.database import Database
from app.services.hcm_golden_rules import bind_and_persist_hcm_golden_rules
from app.services.knowledge_center_service import KnowledgeCenterService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / "data/sqlite/zoe_cdss_knowledge.db")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "snapshot.db"
        with sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro", uri=True) as src, sqlite3.connect(path) as dst:
            src.backup(dst)
        db = Database(path)
        KnowledgeCenterService(db, Settings(_env_file=None, sqlite_path=path, data_dir=Path(tmp)))
        rules = bind_and_persist_hcm_golden_rules(db)
        print("# HCM 逐条件图谱核对清单\n")
        print("同一指南重复上传会产生多个页码线索。原文检索线索不等于审核通过。已核验仅表示候选关系满足程序检查。\n")
        print("|规则|条件|原文线索（文档尾号和页码）|图谱目标、边 ID 和状态|")
        print("|---|---|---|---|")
        for rule in rules:
            for claim in rule["claims"]:
                pages = dict.fromkeys(f"{p['doc_id'][-6:]} p.{p['page']}" + ("" if p["eligible"] else " 待复核")
                                      for p in claim["passages"])
                targets = [f"{e['target']} `{e['edge_id']}` {e['reason']}" for e in claim["candidates"]]
                print("|" + "|".join(str(s).replace("|","\\|").replace("\n"," ") for s in (
                    rule["id"],claim["name"],"、".join(pages) or "未匹配","<br>".join(targets) or "无候选关系")) + "|")


if __name__ == "__main__":
    main()
