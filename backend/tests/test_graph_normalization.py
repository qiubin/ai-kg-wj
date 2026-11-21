import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center.normalization import (
    build_graph_normalization_maps,
    normalize_graph_output,
)
from app.services.knowledge_center_service import KnowledgeCenterService


GRAPH_LLM_CHINESE = json.dumps(
    {
        "nodes": [
            {"label": "疾病", "name": "糖尿病"},
            {"label": "药品", "name": "二甲双胍"},
        ],
        "relationships": [
            {"start": "糖尿病", "type": "药品", "end": "二甲双胍"},
        ],
    },
    ensure_ascii=False,
)


def install_fake_llm(service: KnowledgeCenterService, graph_response: str, entity_names: list[str]) -> None:
    entity_response = json.dumps(
        {"items": [{"name": name, "label": "Drug" if name == "二甲双胍" else "Disease"} for name in entity_names]},
        ensure_ascii=False,
    )

    async def fake_chat(
        user: str, system: str = "", model: str | None = None, temperature: float = 0.2,
        max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs,
    ) -> str:
        if "每个实体附带类型" in user:  # graph entity identification marker
            return entity_response
        if "实体类型定义" in user:  # graph focused-extraction marker
            return graph_response
        raise AssertionError("unexpected prompt: " + user[:120])

    service.llm._chat = fake_chat  # type: ignore[method-assign]


class GraphNormalizationUnitTest(unittest.TestCase):
    def test_split_by_sections_respects_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(
                data_dir=tmp,
                upload_dir=tmp,
                parsed_dir=tmp,
                sqlite_path=Path(tmp) / "t.db",
                llm_api_url="http://fake-llm.test",
                llm_model="m",
            )
            service = KnowledgeCenterService(Database(settings.sqlite_path), settings)
            text = "## 甲\n" + "高血压是常见的心血管疾病。" * 20 + "\n## 乙\n" + "糖尿病也很常见。" * 20
            segments = service._split_by_sections(text, limit=40)
            self.assertTrue(segments)
            self.assertTrue(all(len(segment) <= 40 for segment in segments))
            self.assertGreaterEqual(len(segments), 5)

    def test_template_classname_wins_over_alias(self):
        label_map, _ = build_graph_normalization_maps(
            [{"classCode": "Foo", "className": "疾病"}], []
        )
        self.assertEqual(label_map["疾病"], "Foo")
        # Built-in aliases still fill the gaps for undeclared classes.
        self.assertEqual(label_map["药品"], "Medication")

    def test_mixed_chinese_english_labels_normalize_to_one_type(self):
        node_classes = [
            {"classCode": "Disease", "className": "疾病"},
            {"classCode": "Drug", "className": "药品"},
        ]
        data = {
            "nodes": [
                {"label": "疾病", "name": "高血压"},
                {"label": "Disease", "name": "高血压"},
                {"label": "药品", "name": "二甲双胍"},
            ],
            "relationships": [],
        }
        out = normalize_graph_output(node_classes, [], data)
        self.assertEqual({n["label"] for n in out["nodes"]}, {"Disease", "Drug"})
        self.assertEqual(sum(1 for n in out["nodes"] if n["name"] == "高血压"), 2)

    def test_relation_types_normalize_to_codes(self):
        relation_templates = [
            {"relationCode": "HAS_DRUG", "relationName": "药品"},
            {"relationCode": "HAS_SYMPTOM", "relationName": "症状"},
        ]
        data = {
            "nodes": [],
            "relationships": [
                {"start": "a", "type": "药品", "end": "b"},
                {"start": "a", "type": "检查", "end": "c"},
                {"start": "a", "type": "并发症(DISEASE_HAS_COMPLICATION)", "end": "d"},
                {"start": "a", "type": "RECOMMEND_LAB_CHECK", "end": "e"},
            ],
        }
        out = normalize_graph_output([], relation_templates, data)
        types = [r["type"] for r in out["relationships"]]
        self.assertEqual(
            types,
            ["HAS_DRUG", "RECOMMEND_CHECK", "DISEASE_HAS_COMPLICATION", "RECOMMEND_LAB_CHECK"],
        )

    def test_unknown_label_is_kept(self):
        data = {"nodes": [{"label": "神秘类别", "name": "x"}], "relationships": []}
        out = normalize_graph_output([], [], data)
        self.assertEqual(out["nodes"][0]["label"], "神秘类别")


class GraphNormalizationPipelineTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            llm_api_url="http://fake-llm.test/v1/chat/completions",
            llm_model="fake-test-model",
        )
        settings.ensure_dirs()
        return settings

    def seed_document(self, db: Database) -> str:
        doc_id = "doc_graph_norm"
        now = utc_now()
        text = "疾病：糖尿病\n推荐药品：二甲双胍\n"
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, "demo.md", "糖尿病诊疗", "text/markdown", "parsed", "demo.md", now, now),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("chunk_graph_norm", doc_id, "糖尿病诊疗", text, 1, "demo", 0, "{}", now),
            )
        return doc_id

    async def test_identify_covers_all_segments_and_dedups(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            settings.llm_graph_identify_segment_chars = 20
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            text = (
                "## 一\n高血压是常见病。\n"
                "## 二\n糖尿病也很常见。\n"
                "## 三\n脑卒中是并发症。\n"
            )
            seen: list[str] = []

            async def fake_chat(
                user: str, system: str = "", model: str | None = None, temperature: float = 0.2,
                max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs,
            ) -> str:
                # Overlapping slices may carry several keywords; match the most
                # specific one first so each section's entities are returned.
                if "糖尿病" in user:
                    names = ["糖尿病", "高血压"]
                elif "脑卒中" in user:
                    names = ["脑卒中"]
                else:
                    names = ["高血压", "冠心病"]
                seen.append(user)
                return json.dumps(
                    {"items": [{"name": n, "label": "Disease"} for n in names]},
                    ensure_ascii=False,
                )

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = await service._identify_graph_entities(
                text, [{"classCode": "Disease", "className": "疾病"}], "fake-model"
            )
            names = sorted(entity["name"] for entity in entities)
            # 核心断言：三个分段的实体都被召回，且全局去重（高血压出现于两个分段）
            self.assertEqual(names.count("高血压"), 1)
            for expected in ["冠心病", "糖尿病", "脑卒中", "高血压"]:
                self.assertIn(expected, names)
            self.assertTrue(all(entity["label"] == "Disease" for entity in entities))
            self.assertGreaterEqual(len(seen), 3)

    async def test_identify_survives_single_slice_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            settings.llm_graph_identify_segment_chars = 20
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            text = (
                "## 一\n高血压是常见病。\n"
                "## 二\n糖尿病也很常见。\n"
                "## 三\n脑卒中是并发症。\n"
            )

            async def fake_chat(
                user: str, system: str = "", model: str | None = None, temperature: float = 0.2,
                max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs,
            ) -> str:
                if "糖尿病" in user:
                    raise RuntimeError("slice failed")
                names = ["脑卒中"] if "脑卒中" in user else ["高血压"]
                return json.dumps(
                    {"items": [{"name": n, "label": "Disease"} for n in names]},
                    ensure_ascii=False,
                )

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = await service._identify_graph_entities(
                text, [{"classCode": "Disease", "className": "疾病"}], "fake-model"
            )
            # 失败分段（糖尿病）被隔离，其余分段照常召回
            names = {entity["name"] for entity in entities}
            self.assertIn("高血压", names)
            self.assertIn("脑卒中", names)
            self.assertNotIn("糖尿病", names)

    async def test_extraction_persists_canonical_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            install_fake_llm(service, GRAPH_LLM_CHINESE, entity_names=["糖尿病", "二甲双胍"])
            doc_id = self.seed_document(db)

            gt = service.save_template(
                "g",
                "graph",
                {
                    "node_classes": [
                        {"classCode": "Disease", "className": "疾病"},
                        {"classCode": "Drug", "className": "药品"},
                    ],
                    "relation_templates": [
                        {
                            "sourceClassCode": "Disease",
                            "targetClassCode": "Drug",
                            "relationCode": "HAS_DRUG",
                            "relationName": "药品",
                        }
                    ],
                },
            )
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=None,
                graph_template_id=gt["id"],
                knowledge_type="9999",
            )
            self.assertEqual(result["status"], "success")

            with db.connect() as conn:
                nodes = conn.execute(
                    "SELECT label, name FROM kg_nodes WHERE doc_id = ?", (doc_id,)
                ).fetchall()
                rels = conn.execute(
                    "SELECT relation_type FROM kg_relationships WHERE doc_id = ?", (doc_id,)
                ).fetchall()

            labels = {row["label"] for row in nodes}
            self.assertEqual(labels, {"Disease", "Drug"})
            self.assertEqual(
                {row["name"] for row in nodes if row["label"] == "Disease"},
                {"糖尿病"},
            )
            self.assertEqual([row["relation_type"] for row in rels], ["HAS_DRUG"])


if __name__ == "__main__":
    unittest.main()
