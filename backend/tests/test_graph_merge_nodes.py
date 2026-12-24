"""人工合并节点（merge_graph_nodes）的回归测试。

审核期发现抽取归并漏掉的同病异名节点，在图谱页合并：关系端点迁移、
自环/重复边清理、属性合并、merged_into 溯源、可选字典同义词沉淀。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_center_service import KnowledgeCenterService


def make_service(root: str) -> KnowledgeCenterService:
    settings = Settings(
        data_dir=Path(root),
        upload_dir=Path(root) / "uploads",
        parsed_dir=Path(root) / "parsed",
        sqlite_path=Path(root) / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return KnowledgeCenterService(Database(settings.sqlite_path), settings)


def seed_nodes(service: KnowledgeCenterService) -> tuple[str, str]:
    """两个同病异名 Disease 节点 + 交错的关系边。"""
    with service.db.connect() as conn:
        now = "2026-10-26T00:00:00Z"
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "evidence_json, dict_code, dict_term_code, created_at, updated_at) "
            "VALUES ('n_src','d1','Disease','急性 ST 段抬高型心肌梗死', ?, 'active', ?, '','', ?, ?)",
            (json.dumps({"name": "急性 ST 段抬高型心肌梗死", "icd10": "I21.3"}, ensure_ascii=False),
             json.dumps({}, ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "evidence_json, dict_code, dict_term_code, created_at, updated_at) "
            "VALUES ('n_tgt','d1','Disease','STEMI', ?, 'active', ?, 'ICD10_DICT','I21.300x004', ?, ?)",
            (json.dumps({"name": "STEMI"}, ensure_ascii=False),
             json.dumps({}, ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('n_sym','d1','Symptom','胸痛','{}','active', ?, ?)", (now, now),
        )
        rel_rows = [
            ("r1", "n_src", "急性 ST 段抬高型心肌梗死", "n_sym", "胸痛", "HAS_SYMPTOM"),
            # 与 r1 迁移后重复（同 doc/start/type/end）
            ("r2", "n_tgt", "STEMI", "n_sym", "胸痛", "HAS_SYMPTOM"),
            # source 与 target 互指：迁移后成自环，应删
            ("r3", "n_src", "急性 ST 段抬高型心肌梗死", "n_tgt", "STEMI", "ALIAS_IS"),
        ]
        for rid, s, sn, e, en, t in rel_rows:
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, "
                "end_node_id, end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'd1', ?, ?, ?, ?, ?, ?, '{}', 'active', ?, ?)",
                (rid, s, sn, e, en, t, t, now, now),
            )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
            "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
            "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
            "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
            "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
            "icd_category, is_core, extra_json, created_at, updated_at) "
            "VALUES ('t_stemi','I21.300x004','急性ST段抬高型心肌梗死','[]','disease','','0','{}', ?, ?)",
            (now, now),
        )
    return "n_src", "n_tgt"

class MergeGraphNodesTest(unittest.TestCase):
    def test_merge_migrates_relations_and_marks_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            source_id, target_id = seed_nodes(service)
            result = service.merge_graph_nodes(source_id, target_id, also_dict_synonym=True)

            self.assertEqual(result["canonical"], "STEMI")
            self.assertGreaterEqual(result["migrated_relationships"], 1)
            self.assertGreaterEqual(result["deduplicated_relationships"], 1)

            with service.db.connect() as conn:
                # source 已标记合并，不再以普通状态出现
                src = conn.execute("SELECT status, merged_into FROM kg_nodes WHERE id='n_src'").fetchone()
                self.assertEqual(src["status"], "merged")
                self.assertEqual(src["merged_into"], target_id)
                # 非自环关系全部指向 target 且无重复
                rels = conn.execute(
                    "SELECT start_node_id, end_node_id, relation_type FROM kg_relationships "
                    "WHERE start_node_id = end_node_id"
                ).fetchall()
                self.assertEqual(len(rels), 0, "自环应全部删除")
                kept = conn.execute(
                    "SELECT COUNT(*) FROM kg_relationships WHERE doc_id='d1'"
                ).fetchone()[0]
                self.assertEqual(kept, 1, "去重后只剩一条 STEMI->胸痛")
                row = conn.execute(
                    "SELECT start_node_name, end_node_name FROM kg_relationships WHERE doc_id='d1'"
                ).fetchone()
                self.assertEqual(row["start_node_name"], "STEMI")
                # 属性合并：target 空缺的 icd10 由 source 补上
                tgt = conn.execute("SELECT properties_json, evidence_json FROM kg_nodes WHERE id='n_tgt'").fetchone()
                props = json.loads(tgt["properties_json"])
                self.assertEqual(props.get("icd10"), "I21.3", "target 空缺的 icd10 由 source 补上")
                evidence = json.loads(tgt["evidence_json"])
                self.assertIn("急性 ST 段抬高型心肌梗死", evidence.get("aliases", []))
                # 字典同义词已沉淀
                term = conn.execute(
                    "SELECT synonyms_json FROM nlp_lexicon_terms WHERE code='I21.300x004'"
                ).fetchone()
                self.assertIn("急性 ST 段抬高型心肌梗死", json.loads(term["synonyms_json"]))

    def test_merge_rejects_cross_label_and_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            source_id, target_id = seed_nodes(service)
            with service.db.connect() as conn:
                conn.execute("UPDATE kg_nodes SET label='Symptom' WHERE id='n_src'")
            with self.assertRaises(ValueError):
                service.merge_graph_nodes(source_id, target_id)
            # 恢复 label 合并后，重复合并应被拒
            with service.db.connect() as conn:
                conn.execute("UPDATE kg_nodes SET label='Disease' WHERE id='n_src'")
            service.merge_graph_nodes(source_id, target_id)
            with self.assertRaises(ValueError):
                service.merge_graph_nodes(source_id, target_id)


if __name__ == "__main__":
    unittest.main()
