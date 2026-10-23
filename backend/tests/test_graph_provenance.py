"""溯源链路单测：结构化 evidence_json 落库 + 业务库 PROPERTIES 脱水。

覆盖三个边界：
1. _node_source_evidence：新格式 dict（mention + properties spans）→
   自包含 source/evidence（quote+page+section，chunk 引用丢弃）；
   旧格式 list（历史数据）降级为 mention-only；空/坏 JSON 安全。
2. _rel_properties：关系 PROPERTIES 追加 source/evidence（新 dict 格式
   与旧 list 格式）。
3. update_kg_node：人工改值的属性条目删除、未改值保留。
"""

import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.business_sync_service import BusinessSyncService


def make_service():
    tmp = tempfile.mkdtemp()
    settings = Settings(
        data_dir=Path(tmp),
        upload_dir=Path(tmp) / "uploads",
        parsed_dir=Path(tmp) / "parsed",
        sqlite_path=Path(tmp) / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    return db, BusinessSyncService(db, settings)


def structured_evidence() -> dict:
    """One fully-populated new-format evidence document."""
    return {
        "mention": {
            "quote": "高血压是最常见的心血管疾病之一",
            "section": "概述",
            "page_no": 1,
        },
        "properties": {
            "commonSymptom": {
                "chunk_index": 18,
                "page_no": 5,
                "section_title": "临床表现",
                "start": 32,
                "end": 61,
                "quote": "常见症状为头痛、眩晕",
                "score": 0.92,
                "status": "fuzzy",
            },
        },
    }


class NodeSourceEvidenceTest(unittest.TestCase):
    def setUp(self):
        _, self.service = make_service()

    def node(self, evidence: object) -> dict:
        raw = evidence if isinstance(evidence, str) else (
            json.dumps(evidence, ensure_ascii=False) if evidence else ""
        )
        return {"doc_id": "doc_1", "evidence_json": raw}

    def test_new_format_dehydrates_to_source_and_evidence(self):
        source, evidence = self.service._node_source_evidence(
            self.node(structured_evidence()), "中国高血压防治指南2024.pdf"
        )
        # source: doc title + mention page; quote 不进 source
        self.assertEqual(source["doc"], "中国高血压防治指南2024.pdf")
        self.assertEqual(source["page"], 1)
        self.assertEqual(source["section"], "概述")
        self.assertNotIn("quote", source)
        # evidence: mention 保留原句，属性 span 只留 quote/page/section
        self.assertEqual(evidence["_mention"]["quote"], "高血压是最常见的心血管疾病之一")
        span = evidence["commonSymptom"]
        self.assertEqual(span["quote"], "常见症状为头痛、眩晕")
        self.assertEqual(span["page"], 5)
        self.assertEqual(span["section"], "临床表现")
        # chunk 引用必须被丢弃（业务库无法反查）
        self.assertNotIn("chunk_index", span)
        self.assertNotIn("start", span)
        self.assertNotIn("score", span)

    def test_legacy_list_format_degrades_to_mention_only(self):
        source, evidence = self.service._node_source_evidence(
            self.node(["某句旧的实体识别引文"]), "指南.pdf"
        )
        self.assertEqual(source, {"doc": "指南.pdf"})
        self.assertEqual(evidence, {"_mention": {"quote": "某句旧的实体识别引文"}})

    def test_empty_and_corrupt_evidence_are_safe(self):
        for raw in ("", None, "not-json{"):
            source, evidence = self.service._node_source_evidence(
                self.node(raw), "指南.pdf"
            )
            self.assertEqual(source, {"doc": "指南.pdf"})
            self.assertEqual(evidence, {})

    def test_unaligned_property_is_absent(self):
        doc = structured_evidence()
        # 模型改写值：对齐失败 -> 无条目（缺 = 无依据信号）
        doc["properties"] = {"paraphrased": {
            "quote": "", "page_no": 0, "section_title": "",
        }}
        doc["properties"].pop("paraphrased")
        source, evidence = self.service._node_source_evidence(self.node(doc), "d.pdf")
        self.assertNotIn("properties", evidence)
        self.assertNotIn("paraphrased", evidence)

    def test_quote_truncated_to_200(self):
        doc = structured_evidence()
        doc["mention"]["quote"] = "长" * 500
        _, evidence = self.service._node_source_evidence(self.node(doc), "d.pdf")
        self.assertEqual(len(evidence["_mention"]["quote"]), 200)


class RelPropertiesTest(unittest.TestCase):
    def setUp(self):
        _, self.service = make_service()

    def rel(self, evidence: object, props: object = None) -> dict:
        raw = evidence if isinstance(evidence, str) else (
            json.dumps(evidence, ensure_ascii=False) if evidence else ""
        )
        return {
            "doc_id": "doc_1",
            "evidence_json": raw,
            "properties_json": json.dumps(props or {}, ensure_ascii=False),
        }

    def test_new_format_rel_evidence(self):
        rel = self.rel({"quote": "高血压患者推荐起始联合降压治疗",
                        "page_no": 12, "section_title": "治疗"})
        out = json.loads(self.service._rel_properties(rel, {"doc_1": "指南.pdf"}))
        self.assertEqual(out["source"], {"doc": "指南.pdf", "page": 12, "section": "治疗"})
        self.assertEqual(out["evidence"]["quote"], "高血压患者推荐起始联合降压治疗")
        self.assertEqual(out["evidence"]["page"], 12)

    def test_legacy_list_rel_evidence(self):
        out = json.loads(self.service._rel_properties(
            self.rel(["旧引句"]), {"doc_1": "指南.pdf"}
        ))
        self.assertEqual(out["source"], {"doc": "指南.pdf"})
        self.assertEqual(out["evidence"], {"quote": "旧引句"})

    def test_no_evidence_keeps_props_clean(self):
        out = json.loads(self.service._rel_properties(
            self.rel(None, props={"k": "v"}), {"doc_1": "指南.pdf"}
        ))
        self.assertEqual(out, {"k": "v", "source": {"doc": "指南.pdf"}})

    def test_existing_props_preserved(self):
        out = json.loads(self.service._rel_properties(
            self.rel(None, props={"weight": 0.9}), {"doc_1": "指南.pdf"}
        ))
        self.assertEqual(out["weight"], 0.9)
        self.assertIn("source", out)


class UpdateKgNodeEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.db, self.service = make_service()
        # 直接建 kg_nodes 行（绕过抽取管线），带结构化证据。
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                "quality_score, quality_flags, evidence_json, confidence, source_section, "
                "dict_code, dict_term_code, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "kg_node_t1", "doc_1", "Disease", "高血压", "",
                    json.dumps({"commonSymptom": "头痛、眩晕", "icd10": "I10"}, ensure_ascii=False),
                    "active", 1.0, "[]",
                    json.dumps({
                        "mention": {"quote": "高血压…", "section": "概述", "page_no": 1},
                        "properties": {
                            "commonSymptom": {"quote": "常见症状为头痛、眩晕", "page_no": 5,
                                              "section_title": "临床表现", "chunk_index": 18,
                                              "start": 32, "end": 61, "score": 0.9, "status": "fuzzy"},
                        },
                    }, ensure_ascii=False),
                    0.8, "概述", "", "", now, now,
                ),
            )

    def get_evidence(self) -> dict:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT evidence_json FROM kg_nodes WHERE id = 'kg_node_t1'"
            ).fetchone()
        return json.loads(row["evidence_json"])

    def test_changed_property_loses_its_span(self):
        from app.services.knowledge_center_service import KnowledgeCenterService
        kcs = KnowledgeCenterService(self.db, Settings())
        kcs.update_kg_node(
            "kg_node_t1",
            properties={"commonSymptom": "人工改写后的症状", "icd10": "I10"},
        )
        evidence = self.get_evidence()
        self.assertNotIn("commonSymptom", evidence["properties"])
        # mention 与未改属性不受影响
        self.assertIn("quote", evidence["mention"])

    def test_unchanged_properties_keep_spans(self):
        from app.services.knowledge_center_service import KnowledgeCenterService
        kcs = KnowledgeCenterService(self.db, Settings())
        kcs.update_kg_node(
            "kg_node_t1",
            properties={"commonSymptom": "头痛、眩晕", "icd10": "I10"},
        )
        evidence = self.get_evidence()
        self.assertIn("commonSymptom", evidence["properties"])


if __name__ == "__main__":
    unittest.main()
