import json
import re
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.evidence_retrieval_service_v2 import EvidenceRetriever
from app.services.knowledge_center_service import KnowledgeCenterService

# ── Fake LLM responses (deterministic, no network) ──

KNOWLEDGE_LLM_RESPONSE = json.dumps(
    {
        "properties": {},
        "content": {
            "summary": "二甲双胍是常用降糖药。",
            "symptom": "多饮、多尿",
            "laiyuan": "测试指南",
        },
    },
    ensure_ascii=False,
)

GRAPH_LLM_RESPONSE = json.dumps(
    {
        "nodes": [
            {"label": "Disease", "name": "糖尿病"},
            {"label": "Symptom", "name": "多饮"},
            {"label": "Drug", "name": "二甲双胍"},
            {"label": "Check", "name": "糖化血红蛋白"},
        ],
        "relationships": [
            {"start": "糖尿病", "type": "HAS_SYMPTOM", "end": "多饮"},
            {"start": "糖尿病", "type": "RECOMMEND_DRUG", "end": "二甲双胍"},
            {"start": "糖尿病", "type": "RECOMMEND_CHECK", "end": "糖化血红蛋白"},
        ],
    },
    ensure_ascii=False,
)

# Narrow responses matching the minimal templates used by delete tests
# (strict schema rejects output keys/labels that the template does not declare).
KNOWLEDGE_LLM_SINGLE = json.dumps(
    {"content": {"summary": "二甲双胍是常用降糖药。"}},
    ensure_ascii=False,
)

GRAPH_LLM_NARROW = json.dumps(
    {
        "nodes": [
            {"label": "Disease", "name": "糖尿病"},
            {"label": "Drug", "name": "二甲双胍"},
        ],
        "relationships": [{"start": "糖尿病", "type": "RECOMMEND_DRUG", "end": "二甲双胍"}],
    },
    ensure_ascii=False,
)

GRAPH_LLM_SINGLE = json.dumps(
    {"nodes": [{"label": "Disease", "name": "糖尿病"}], "relationships": []},
    ensure_ascii=False,
)


def install_fake_llm(
    service: KnowledgeCenterService,
    knowledge_response: str = KNOWLEDGE_LLM_RESPONSE,
    graph_response: str = GRAPH_LLM_RESPONSE,
    entity_names: list[str] | None = None,
) -> None:
    """Replace LLMClient._chat with a deterministic fake keyed on prompt content.

    Retrieval-first pipelines call the model three ways: graph entity
    identification ("每个实体附带类型"), focused graph extraction
    ("实体类型定义") and knowledge field extraction (anything else).
    """
    if entity_names is None:
        entity_names = ["糖尿病", "多饮", "二甲双胍", "糖化血红蛋白"]
    name_labels = {"糖尿病": "Disease", "多饮": "Symptom", "二甲双胍": "Drug", "糖化血红蛋白": "Check"}
    entity_response = json.dumps(
        {"items": [{"name": name, "label": name_labels.get(name, "Disease")} for name in entity_names]},
        ensure_ascii=False,
    )

    async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
        if "每个实体附带类型" in user:  # graph entity identification marker
            return entity_response
        if "实体类型定义" in user:  # graph focused-extraction marker
            return graph_response
        return knowledge_response

    service.llm._chat = fake_chat  # type: ignore[method-assign]


class GraphTemplateClosureTest(unittest.IsolatedAsyncioTestCase):
    """单类模板必须能被自动补成"关系端点齐全"的多类模板。

    用户只选「疾病 图谱模型」，症状/检验/检查由后端按关系定义自动带出。
    """

    def make_service(self, root: Path) -> KnowledgeCenterService:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        service = KnowledgeCenterService(Database(settings.sqlite_path), settings)
        # 类目录取自模板表（v3 内置模板 2026-11 起仅剩依据两个），
        # 闭包测试用到的 Symptom/ExamItem 需要模板表里有定义。
        with service.db.connect() as conn:
            now = "2026-11-04T00:00:00Z"
            for code, name in [("Symptom", "症状"), ("ExamItem", "检查项目")]:
                conn.execute(
                    "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                    "VALUES (?, ?, 'graph', ?, ?, ?)",
                    (f"tpl_test_{code}", f"{name} 图谱模型", json.dumps({
                        "node_classes": [{
                            "classCode": code, "className": name,
                            "properties": [{"code": "name", "name": "标准主名称"}],
                        }],
                        "relation_templates": [],
                    }, ensure_ascii=False), now, now),
                )
        return service

    def payload(self) -> dict:
        return {
            "node_classes": [{
                "classCode": "Disease",
                "className": "疾病",
                "properties": [
                    {"code": "name", "name": "标准主名称"},
                    {"code": "description", "name": "定义/描述"},
                ],
            }],
            "relation_templates": [
                {"relationCode": "has_symptom", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
                {"relationCode": "has_exam_item", "sourceClassCode": "Disease", "targetClassCode": "ExamItem"},
                {"relationCode": "supported_by_evidence", "sourceClassCode": "Disease", "targetClassCode": "Evidence"},
            ],
        }

    async def test_relation_targets_are_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            expanded = service._expand_graph_template_closure(self.payload())
            codes = {nc.get("classCode") for nc in expanded["node_classes"]}
            self.assertIn("Disease", codes)
            self.assertIn("Symptom", codes, "关系目标类必须补进来，否则端点永远不存在")
            self.assertIn("ExamItem", codes)
            # 补进来的类必须带属性定义（模型要它才知道抽什么）
            symptom = next(nc for nc in expanded["node_classes"] if nc.get("classCode") == "Symptom")
            self.assertTrue(symptom.get("properties"))

    async def test_metadata_classes_are_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            expanded = service._expand_graph_template_closure(self.payload())
            codes = {nc.get("classCode") for nc in expanded["node_classes"]}
            self.assertNotIn("Evidence", codes, "元数据类不应被抽成实体节点")

    async def test_closure_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            service.settings.graph_closure_enabled = False
            expanded = service._expand_graph_template_closure(self.payload())
            self.assertEqual(len(expanded["node_classes"]), 1)

    async def test_already_closed_template_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            payload = self.payload()
            payload["node_classes"].append({"classCode": "Symptom", "className": "症状", "properties": [{"code": "name"}]})
            payload["relation_templates"] = [
                {"relationCode": "has_symptom", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
            ]
            expanded = service._expand_graph_template_closure(payload)
            self.assertEqual(len(expanded["node_classes"]), 2)

    async def test_cache_strategy_sensitive_to_template_changes(self):
        """模板变化必须击穿抽取缓存：strategy 含模板指纹。

        事故背景：治疗方案模板关系被清空后修复重抽，旧缓存（strategy 只含
        门限参数）直接命中，修复被完全掩盖，线上表现为"改了模板没生效"。
        """
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            base = self.payload()
            s1 = service._graph_cache_strategy(base)
            s2 = service._graph_cache_strategy(self.payload())  # 等价 payload
            self.assertEqual(s1, s2, "相同模板的 strategy 必须稳定")
            self.assertIn("tpl=", s1)

            changed = self.payload()
            changed["relation_templates"].append(
                {"relationCode": "has_drug", "sourceClassCode": "Disease", "targetClassCode": "Drug"}
            )
            s3 = service._graph_cache_strategy(changed)
            self.assertNotEqual(s1, s3, "关系模板变化必须改变 strategy（击穿缓存）")

            # 知识侧同型防护：spec 变化 -> strategy 变化
            spec_a = {"properties": [{"id": "name"}], "catalog": []}
            spec_b = {"properties": [{"id": "name"}, {"id": "definition"}], "catalog": []}
            self.assertIn("tpl=", service._knowledge_cache_strategy(spec_a))
            self.assertNotEqual(
                service._knowledge_cache_strategy(spec_a),
                service._knowledge_cache_strategy(spec_b),
            )


class KnowledgeCenterServiceTest(unittest.IsolatedAsyncioTestCase):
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

    async def test_generated_nodes_ordered_by_review_priority(self):
        """审核队列排序：可疑项优先（未知类型 > 孤立别名 > 空属性 > 缺证据 > 正常）。"""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            rows = [
                ("n_normal", '["name_only_class"]', 0.90),
                ("n_noev", '["no_evidence"]', 0.50),
                ("n_empty", '["props_empty"]', 0.40),
                ("n_alias", '["orphan_alias"]', 0.70),
                ("n_unknown", '["unknown_type"]', 0.80),
            ]
            with db.connect() as conn:
                for node_id, flags, score in rows:
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
                        "quality_score, quality_flags, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
                        (node_id, "doc_x", "Disease", node_id, "{}", score, flags,
                         "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
                    )
            generated = service.list_generated(page=1, page_size=10)
            order = [n["id"] for n in generated["kg_nodes"]]
            self.assertEqual(order, ["n_unknown", "n_alias", "n_empty", "n_noev", "n_normal"])

    async def test_pending_nodes_also_use_review_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            with db.connect() as conn:
                for node_id, flags in (("p_normal", "[]"), ("p_empty", '["props_empty"]')):
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
                        "quality_score, quality_flags, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 'pending', 0.4, ?, ?, ?)",
                        (node_id, "doc_x", "Symptom", node_id, "{}", flags,
                         "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
                    )
            generated = service.list_generated(page=1, page_size=10)
            self.assertEqual([n["id"] for n in generated["kg_pending_nodes"]], ["p_empty", "p_normal"])

    def seed_document(self, db: Database) -> str:
        doc_id = "doc_demo"
        now = utc_now()
        text = "\n".join(
            [
                "疾病：糖尿病",
                "症状：多饮、多尿",
                "推荐药品：二甲双胍",
                "推荐检查：糖化血红蛋白",
                "概述：二甲双胍是常用降糖药。",
                "来源：测试指南",
            ]
        )
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, "demo.md", "糖尿病诊疗", "text/markdown", "parsed", "demo.md", now, now),
            )
            conn.execute(
                """
                INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("chunk_demo", doc_id, "糖尿病诊疗", text, 1, "demo", 0, "{}", now),
            )
        return doc_id

    def make_service_impl(self, root: Path, with_llm: bool = True) -> tuple[KnowledgeCenterService, Database]:
        settings = self.make_settings(Path(root))
        if not with_llm:
            settings.llm_api_url = None
        # These tests count LLM calls exactly; the light-model enhancement
        # passes (query expansion) are disabled for determinism.
        settings.llm_model_light = ""
        db = Database(settings.sqlite_path)
        service = KnowledgeCenterService(db, settings)
        return service, db

    def save_templates(self, service: KnowledgeCenterService) -> tuple[dict, dict]:
        knowledge_template = service.save_template(
            name="知识模板",
            template_type="knowledge",
            payload={
                "1": {
                    "comment": "疾病知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "symptom", "label": "症状"},
                        {"id": "laiyuan", "label": "来源"},
                    ],
                    "content": {},
                }
            },
        )
        graph_template = service.save_template(
            name="图谱模板",
            template_type="graph",
            payload={
                "node_classes": [
                    {"classCode": "Disease", "className": "疾病"},
                    {"classCode": "Symptom", "className": "症状"},
                    {"classCode": "Drug", "className": "药品"},
                    {"classCode": "Check", "className": "检查"},
                ],
                "relation_templates": [
                    {"sourceClassCode": "Disease", "targetClassCode": "Symptom", "relationCode": "HAS_SYMPTOM", "relationName": "相关症状"},
                    {"sourceClassCode": "Disease", "targetClassCode": "Drug", "relationCode": "RECOMMEND_DRUG", "relationName": "推荐用药"},
                    {"sourceClassCode": "Disease", "targetClassCode": "Check", "relationCode": "RECOMMEND_CHECK", "relationName": "推荐检查"},
                ],
            },
        )
        return knowledge_template, graph_template

    async def test_extract_document_creates_knowledge_nodes_and_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=kt["id"],
                graph_template_id=gt["id"],
                knowledge_type="1",
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["indexed_count"], 0)  # no vector index in current project
            self.assertGreaterEqual(result["knowledge_count"], 1)
            self.assertGreaterEqual(result["node_count"], 4)
            self.assertGreaterEqual(result["relationship_count"], 3)

            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            item = data["knowledge_items"][0]
            self.assertEqual(item["content"]["content"]["symptom"], "多饮、多尿")
            # 质量分合格直接生效为 active（免审核直通）
            self.assertEqual(item["status"], "active")
            self.assertTrue(any(node["name"] == "糖尿病" for node in data["kg_nodes"]))
            self.assertTrue(any(rel["relation_type"] == "RECOMMEND_DRUG" for rel in data["kg_relationships"]))

    async def test_extract_without_llm_config_raises(self):
        """Extraction must fail loudly when no LLM API is configured — no regex fallback."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp, with_llm=False)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            with self.assertRaises(ValueError) as ctx:
                await service.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=kt["id"],
                    graph_template_id=None,
                    knowledge_type="1",
                )
            self.assertIn("LLM", str(ctx.exception))

    async def test_extract_llm_failure_raises_and_job_failed(self):
        """LLM failure must surface as an error, never silently fall back."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            async def broken_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                raise RuntimeError("llm down")

            service.llm._chat = broken_chat  # type: ignore[method-assign]

            with self.assertRaises(RuntimeError):
                await service.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=kt["id"],
                    graph_template_id=gt["id"],
                    knowledge_type="1",
                )
            with service.db.connect() as conn:
                job = conn.execute("SELECT status, message FROM knowledge_extraction_jobs WHERE doc_id = ?", (doc_id,)).fetchone()
            self.assertEqual(job["status"], "failed")

    async def test_runtime_model_config_and_json_retry_uses_same_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.settings.llm_model = "stale-environment-model"
            service.llm.sys_config.save_configs_batch({
                "llm_model": "configured-primary-model",
            })
            doc_id = self.seed_document(db)
            kt, _ = self.save_templates(service)
            calls: list[str | None] = []

            async def repair_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                calls.append(model)
                return "not json" if len(calls) == 1 else KNOWLEDGE_LLM_RESPONSE

            service.llm._chat = repair_chat  # type: ignore[method-assign]
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=kt["id"],
                graph_template_id=None,
                knowledge_type="1",
            )

            self.assertEqual(result["status"], "success")
            # 页面配置覆盖 env；JSON 解析失败用同一模型 + 自愈提示词重试。
            self.assertEqual(calls, ["configured-primary-model", "configured-primary-model"])

    async def test_retrieval_first_groups_template_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            properties = [
                {"id": f"prop_{index}", "label": f"属性{index}"}
                for index in range(9)
            ]
            catalog = [
                {"id": f"section_{index}", "label": f"栏目{index}"}
                for index in range(13)
            ]
            template = service.save_template(
                "large-template",
                "knowledge",
                {"comment": "test", "properties": properties, "catalog": catalog},
            )
            calls: list[dict] = []

            async def schema_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                # Field ids come from the prompt's 【目标字段 id｜label】
                # markers so the mock works with or without json_schema mode.
                prop_ids_in_group = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                payload_props = {
                    fid: "测试值"
                    for fid in prop_ids_in_group
                    if fid.startswith("prop_")
                }
                payload_content = {
                    fid: "测试内容"
                    for fid in prop_ids_in_group
                    if fid.startswith("section_")
                }
                payload: dict[str, dict[str, str]] = {}
                if payload_props:
                    payload["properties"] = payload_props
                if payload_content:
                    payload["content"] = payload_content
                calls.append({"prompt": user, "max_tokens": max_tokens, "schema": json_schema})
                return json.dumps(payload, ensure_ascii=False)

            service.llm._chat = schema_chat  # type: ignore[method-assign]
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="9999",
            )

            self.assertEqual(result["status"], "success")
            # ceil((9 + 13) / llm_retrieval_group_fields)
            import math

            expected_calls = math.ceil(
                (9 + 13) / service.settings.llm_retrieval_group_fields
            )
            self.assertEqual(len(calls), expected_calls)
            expected_tokens = service.settings.llm_extract_max_tokens
            self.assertTrue(all(call["max_tokens"] == expected_tokens for call in calls))
            self.assertTrue(all("目标字段" in call["prompt"] for call in calls))

    async def test_second_pass_recovers_weak_fields(self):
        """P2: empty fields with weak evidence get one extra retrieval sweep."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            properties = [
                {"id": f"prop_{index}", "label": f"属性{index}"}
                for index in range(9)
            ]
            catalog = [
                {"id": f"section_{index}", "label": f"栏目{index}"}
                for index in range(13)
            ]
            template = service.save_template(
                "weak-template",
                "knowledge",
                {"comment": "test", "properties": properties, "catalog": catalog},
            )
            import math

            first_sweep_calls = math.ceil((9 + 13) / service.settings.llm_retrieval_group_fields)
            state = {"n": 0}
            calls: list[str] = []

            async def flaky_chat(user: str, **kwargs) -> str:
                state["n"] += 1
                ids = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                if state["n"] <= first_sweep_calls:
                    calls.append("empty:" + ",".join(ids))
                    return json.dumps({"properties": {}, "content": {}}, ensure_ascii=False)
                calls.append("fill:" + ",".join(ids))
                payload_props = {fid: "补扫值" for fid in ids if fid.startswith("prop_")}
                payload_content = {fid: "补扫内容" for fid in ids if fid.startswith("section_")}
                payload: dict[str, dict[str, str]] = {}
                if payload_props:
                    payload["properties"] = payload_props
                if payload_content:
                    payload["content"] = payload_content
                return json.dumps(payload, ensure_ascii=False)

            service.llm._chat = flaky_chat  # type: ignore[method-assign]
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="9999",
            )

            self.assertEqual(result["status"], "success")
            # The second sweep only runs because every field came back empty
            # with weak evidence; it must add exactly ceil(22/6) more calls.
            self.assertGreater(len(calls), first_sweep_calls)
            self.assertEqual(len(calls), first_sweep_calls * 2)

    async def test_group_checkpoint_resume_skips_finished_groups(self):
        """P5: a retried job re-extracts only the group that failed."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            properties = [
                {"id": f"prop_{index}", "label": f"属性{index}"}
                for index in range(9)
            ]
            catalog = [
                {"id": f"section_{index}", "label": f"栏目{index}"}
                for index in range(13)
            ]
            template = service.save_template(
                "ckpt-template",
                "knowledge",
                {"comment": "test", "properties": properties, "catalog": catalog},
            )
            calls: list[str] = []

            async def failing_once_chat(user: str, **kwargs) -> str:
                ids = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                calls.append(",".join(ids))
                if "prop_8" in ids:
                    raise RuntimeError("LLM 知识抽取失败（不降级）: boom")
                payload_props = {fid: "测试值" for fid in ids if fid.startswith("prop_")}
                payload_content = {fid: "测试内容" for fid in ids if fid.startswith("section_")}
                payload: dict[str, dict[str, str]] = {}
                if payload_props:
                    payload["properties"] = payload_props
                if payload_content:
                    payload["content"] = payload_content
                return json.dumps(payload, ensure_ascii=False)

            service.llm._chat = failing_once_chat  # type: ignore[method-assign]
            with self.assertRaises(RuntimeError):
                await service.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=template["id"],
                    graph_template_id=None,
                    knowledge_type="9999",
                )
            first_run_calls = len(calls)

            async def healthy_chat(user: str, **kwargs) -> str:
                ids = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                calls.append(",".join(ids))
                payload_props = {fid: "测试值" for fid in ids if fid.startswith("prop_")}
                payload_content = {fid: "测试内容" for fid in ids if fid.startswith("section_")}
                payload: dict[str, dict[str, str]] = {}
                if payload_props:
                    payload["properties"] = payload_props
                if payload_content:
                    payload["content"] = payload_content
                return json.dumps(payload, ensure_ascii=False)

            service.llm._chat = healthy_chat  # type: ignore[method-assign]
            service.extract_cache.clear()
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="9999",
            )

            self.assertEqual(result["status"], "success")
            # Second run must only re-extract the single failed group.
            self.assertEqual(len(calls) - first_run_calls, 1)

    async def test_truncated_field_group_splits_in_half(self):
        """finish_reason=length on a multi-field group must split the group
        and retry each half instead of failing the job (P2-hardening)."""
        from app.clients.llm_client import LLMTruncationError

        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.settings.llm_second_pass_enabled = False
            doc_id = self.seed_document(db)
            properties = [
                {"id": f"prop_{index}", "label": f"属性{index}"}
                for index in range(4)
            ]
            template = service.save_template(
                "split-template",
                "knowledge",
                {"comment": "test", "properties": properties, "catalog": []},
            )
            calls: list[int] = []

            async def truncating_chat(user: str, **kwargs) -> str:
                ids = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                calls.append(len(ids))
                if len(ids) >= 2:
                    raise LLMTruncationError(
                        "LLM 输出被截断（finish_reason=length）"
                    )
                # Kind-aware payload: prop_* -> properties, others -> content.
                fid = ids[0]
                key = "properties" if fid.startswith("prop_") else "content"
                return json.dumps({key: {fid: "拆分值"}}, ensure_ascii=False)

            service.llm._chat = truncating_chat  # type: ignore[method-assign]
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="9999",
            )

            self.assertEqual(result["status"], "success")
            # Every multi-field call truncated; only single-field calls
            # succeeded, and every declared property ended up filled.
            self.assertGreater(len(calls), 0)
            self.assertEqual(calls.count(1), 5)  # 4 props + default summary
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT content_json FROM knowledge_items WHERE doc_id=?",
                    (doc_id,),
                ).fetchone()
            cj = json.loads(row["content_json"])
            self.assertEqual(
                len([v for v in (cj.get("properties") or {}).values() if str(v).strip()]),
                4,
            )

    async def test_truncated_entity_identification_salvages_names(self):
        """A truncated entity list must be salvaged (pattern-parse the names)
        instead of failing the whole extraction job."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            # Keep the test focused on truncation handling, not quality gates.
            service.settings.llm_min_evidence_coverage = 0
            service.settings.llm_min_quality_score = 0
            doc_id = self.seed_document(db)
            spec = {
                "comment": "疾病知识",
                "item_key": "diseaseName",
                "properties": [
                    {"id": "diseaseName", "label": "疾病名称"},
                    {"id": "symptom", "label": "症状"},
                ],
                "catalog": [{"id": "summary", "label": "概述"}],
                "content": {},
            }
            template = service.save_template(
                "entity-trunc-template", "knowledge", spec
            )
            calls: list[str] = []

            async def truncated_identify_chat(user: str, **kwargs) -> str:
                is_field_call = '{"items"' not in user
                calls.append("field" if is_field_call else "identify")
                if not is_field_call:
                    # Truncated mid-array: no closing brackets at all.
                    return '{"items": [{"name": "高血压"}, {"name": "糖尿'
                ids = re.findall(r"【目标字段 (\w+)｜[^】]*】", user)
                props = {fid: "测试值" for fid in ids if fid.startswith(("prop_", "disease"))}
                content = {
                    fid: "测试内容"
                    for fid in ids
                    if not fid.startswith(("prop_", "disease"))
                }
                payload: dict[str, dict[str, str]] = {}
                if props:
                    payload["properties"] = props
                if content:
                    payload["content"] = content
                return json.dumps(payload, ensure_ascii=False)

            service.llm._chat = truncated_identify_chat  # type: ignore[method-assign]
            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="9999",
            )

            self.assertEqual(result["status"], "success")
            self.assertGreaterEqual(calls.count("identify"), 1)
            # Both salvaged entity names produced one knowledge item each.
            self.assertGreaterEqual(result.get("knowledge_count", 0), 2)

    async def test_delete_knowledge_item_removes_item_and_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service, knowledge_response=KNOWLEDGE_LLM_SINGLE)
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=None, knowledge_type="1")
            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            item_id = data["knowledge_items"][0]["id"]

            result = service.delete_knowledge_item(item_id)

            self.assertEqual(result["deleted_knowledge_items"], 1)
            self.assertGreaterEqual(result["deleted_sections"], 1)
            self.assertEqual(len(service.list_generated()["knowledge_items"]), 0)

    async def test_delete_kg_node_cascades_to_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service, graph_response=GRAPH_LLM_NARROW, entity_names=["糖尿病", "二甲双胍"])
            doc_id = self.seed_document(db)
            gt = service.save_template("g", "graph", {"node_classes": [{"classCode": "Disease", "className": "疾病"}, {"classCode": "Drug", "className": "药品"}], "relation_templates": [{"sourceClassCode": "Disease", "targetClassCode": "Drug", "relationCode": "RECOMMEND_DRUG", "relationName": "推荐用药"}]})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=None, graph_template_id=gt["id"], knowledge_type="9999")
            # 新模型：Disease 有出边、Drug 挂主干，抽取完即入图，无需人工审批
            data = service.list_generated()
            self.assertGreaterEqual(len(data["kg_nodes"]), 2)
            self.assertGreaterEqual(len(data["kg_relationships"]), 1)
            victim = data["kg_nodes"][0]
            rels_before = len(data["kg_relationships"])

            result = service.delete_kg_node(victim["id"])

            self.assertEqual(result["deleted_kg_nodes"], 1)
            self.assertGreater(result["deleted_kg_relationships"], 0)
            after = service.list_generated()
            # 删掉一端会带走那条边：幸存节点若因此失去唯一挂靠，会退回未挂接，
            # 仍留在库里（active + pending 合计少 1）。
            remaining = after["kg_nodes"] + after["kg_pending_nodes"]
            self.assertEqual(len(remaining), len(data["kg_nodes"]) - 1)
            self.assertEqual(len(after["kg_relationships"]), rels_before - result["deleted_kg_relationships"])

    async def test_delete_document_cascade_clears_all_artefacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service, knowledge_response=KNOWLEDGE_LLM_SINGLE, graph_response=GRAPH_LLM_SINGLE, entity_names=["糖尿病"])
            # 本用例验证级联删除：关闭低分物理清除，让未挂接节点留在库里斯
            service.settings.graph_purge_low_score = False
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            gt = service.save_template("g", "graph", {"node_classes": [{"classCode": "Disease", "className": "疾病"}], "relation_templates": []})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=gt["id"], knowledge_type="1")

            stats = service.delete_document_cascade(doc_id)

            self.assertEqual(stats["deleted_knowledge_items"], 1)
            self.assertGreaterEqual(stats["deleted_sections"], 1)
            self.assertGreaterEqual(stats["deleted_kg_nodes"], 1)
            after = service.list_generated()
            self.assertEqual(after["knowledge_items"], [])
            self.assertEqual(after["kg_nodes"], [])
            self.assertEqual(after["kg_pending_nodes"], [])
            self.assertEqual(after["kg_relationships"], [])

    async def test_update_knowledge_item(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service, knowledge_response=KNOWLEDGE_LLM_RESPONSE, entity_names=["糖尿病"])
            doc_id = self.seed_document(db)
            kt, _ = self.save_templates(service)
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=None, knowledge_type="1")
            data = service.list_generated()
            item = data["knowledge_items"][0]

            updated = service.update_knowledge_item(
                item_id=item["id"],
                title="修改后的糖尿病指南",
                content={
                    "content": {"summary": "更新后的概述内容", "symptom": "更新后的症状"},
                    "properties": {"icd10": "E11.9"},
                },
            )
            self.assertEqual(updated["title"], "修改后的糖尿病指南")
            self.assertEqual(updated["content"]["properties"]["icd10"], "E11.9")
            self.assertEqual(updated["content"]["content"]["summary"], "更新后的概述内容")

            # Check in database
            data_after = service.list_generated()
            self.assertEqual(data_after["knowledge_items"][0]["title"], "修改后的糖尿病指南")

    async def test_update_kg_node_cascades_relationship_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service, graph_response=GRAPH_LLM_NARROW, entity_names=["糖尿病", "二甲双胍"])
            doc_id = self.seed_document(db)
            gt = service.save_template("g", "graph", {
                "node_classes": [{"classCode": "Disease", "className": "疾病"}, {"classCode": "Drug", "className": "药品"}],
                "relation_templates": [{"sourceClassCode": "Disease", "targetClassCode": "Drug", "relationCode": "RECOMMEND_DRUG", "relationName": "推荐用药"}]
            })
            await service.extract_document(doc_id=doc_id, knowledge_template_id=None, graph_template_id=gt["id"], knowledge_type="9999")

            data = service.list_generated()
            node_dm = next(n for n in data["kg_nodes"] if n["name"] == "糖尿病")

            updated_node = service.update_kg_node(
                node_id=node_dm["id"],
                name="2型糖尿病",
                label="Disease",
                code="E11",
                properties={"desc": "慢性代谢疾病"},
            )
            self.assertEqual(updated_node["name"], "2型糖尿病")
            self.assertEqual(updated_node["code"], "E11")

            # Verify relationship start_node_name was cascaded
            data_after = service.list_generated()
            for r in data_after["kg_relationships"]:
                if r["start_node_id"] == node_dm["id"]:
                    self.assertEqual(r["start_node_name"], "2型糖尿病")

    async def test_create_and_update_kg_relationship(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            # Create two nodes manually
            node1 = service.update_kg_node  # let's insert nodes directly in table or via service
            with service.db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes (id, doc_id, name, label, code, properties_json, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("n1", doc_id, "高血压", "Disease", "", "{}", "active", "2026-08-19T00:00:00Z", "2026-08-19T00:00:00Z"),
                )
                conn.execute(
                    "INSERT INTO kg_nodes (id, doc_id, name, label, code, properties_json, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("n2", doc_id, "硝苯地平", "Drug", "", "{}", "active", "2026-08-19T00:00:00Z", "2026-08-19T00:00:00Z"),
                )
                conn.commit()

            rel = service.create_kg_relationship(
                payload={
                    "doc_id": doc_id,
                    "start_node_id": "n1",
                    "start_node_name": "高血压",
                    "end_node_id": "n2",
                    "end_node_name": "硝苯地平",
                    "relation_type": "RECOMMEND_DRUG",
                    "relation_name": "降压推荐用药",
                    "status": "active",
                }
            )
            self.assertEqual(rel["relation_name"], "降压推荐用药")

            rel_upd = service.update_kg_relationship(
                rel_id=rel["id"],
                relation_name="一线推荐降压药",
            )
            self.assertEqual(rel_upd["relation_name"], "一线推荐降压药")

    async def test_entity_pre_gate_low_evidence_coverage_skips_llm(self):
        """Entities with evidence coverage < llm_min_evidence_coverage must be skipped without LLM calls."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.settings.llm_min_evidence_coverage = 0.6
            service.settings.llm_min_quality_score = 0.6
            now = utc_now()
            doc_id = "doc_multi_exam"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (doc_id, "exam.md", "检验指南", "text/markdown", "parsed", "exam.md", now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam1", doc_id, "检验指南", "项目：血常规\n概述：血常规是基础血液检验项目。", 1, "概述", 0, "{}", now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam2", doc_id, "检验指南", "项目：血常规\n标本类型：静脉血\n参考范围：4.0-10.0\n检查方法：血液细胞分析仪", 1, "标本与方法", 1, "{}", now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam3", doc_id, "检验指南", "项目：血常规\n临床意义：用于判断感染及贫血。", 1, "临床意义", 2, "{}", now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam4", doc_id, "检验指南", "项目：尿常规\n概述：尿液基础检验\n标本类型：新鲜尿液\n检查方法：试纸条法\n参考范围：阴性\n临床意义：泌尿系疾病筛查", 2, "尿常规", 3, "{}", now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam5", doc_id, "检验指南", "项目：便常规\n概述：粪便基础检验\n标本类型：新鲜粪便\n检查方法：显微镜法\n参考范围：未见异常\n临床意义：消化道出血筛查", 3, "便常规", 4, "{}", now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_exam6", doc_id, "检验指南", "附注说明：复杂血液系统疑似病例可由专家评估后结合骨髓穿刺进一步排查诊断。", 4, "附注说明", 5, "{}", now),
                )

            template = service.save_template(
                name="检验项目模板",
                template_type="knowledge",
                payload={
                    "comment": "用于检验项目抽取",
                    "item_key": "examName",
                    "properties": [
                        {"id": "examName", "label": "检验名称"},
                        {"id": "sample", "label": "标本类型"},
                        {"id": "refRange", "label": "参考范围"},
                        {"id": "method", "label": "检查方法"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "clinical_sig", "label": "临床意义"},
                    ],
                },
            )

            field_group_calls: list[str] = []

            async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                if "列出所有" in user or "识别出所有" in user or "实体的名称" in user or "核心" in user or "重点阐述" in user:
                    return json.dumps({"items": [{"name": "血常规"}, {"name": "骨髓穿刺"}]}, ensure_ascii=False)
                field_group_calls.append(user)
                return json.dumps(
                    {
                        "properties": {"sample": "静脉血", "refRange": "4.0-10.0", "method": "血液细胞分析仪"},
                        "content": {"summary": "血常规是基础检验", "clinical_sig": "用于感染诊断"},
                    },
                    ensure_ascii=False,
                )

            service.llm._chat = fake_chat  # type: ignore[method-assign]

            res = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="2",
            )

            self.assertEqual(res["status"], "success")
            self.assertEqual(res["knowledge_count"], 1)

            # Check that only "血常规" got persisted
            data = service.list_generated()
            items = data["knowledge_items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "血常规")

            # Check that field group calls were only made for 血常规, not 骨髓穿刺
            self.assertTrue(any("血常规" in c for c in field_group_calls))
            self.assertFalse(any("骨髓穿刺" in c for c in field_group_calls))

    async def test_post_gate_low_quality_score_filters_pending_items(self):
        """Single items with quality score < llm_min_quality_score must not be persisted."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.settings.llm_min_quality_score = 0.6

            doc_id = self.seed_document(db)
            template = service.save_template(
                name="疾病模板",
                template_type="knowledge",
                payload={
                    "comment": "疾病",
                    "properties": [
                        {"id": "p1", "label": "属性1"},
                        {"id": "p2", "label": "属性2"},
                        {"id": "p3", "label": "属性3"},
                    ],
                    "catalog": [
                        {"id": "c1", "label": "章节1"},
                        {"id": "c2", "label": "章节2"},
                        {"id": "c3", "label": "章节3"},
                    ],
                },
            )

            # Return only 1 property out of 6 fields (score = 1/6 / 2 = ~16% < 60%)
            async def sparse_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                return json.dumps({"properties": {"p1": "少量值"}, "content": {}}, ensure_ascii=False)

            service.llm._chat = sparse_chat  # type: ignore[method-assign]

            res = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="1",
            )

            self.assertEqual(res["status"], "success")
            self.assertEqual(res["knowledge_count"], 0)
            data = service.list_generated()
            self.assertEqual(data["knowledge_items"], [])

    async def test_all_entities_skipped_by_quality_gate_marks_job_success(self):
        """When all identified entities have low coverage, job finishes as success with explanatory message."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.settings.llm_min_evidence_coverage = 0.6

            now = utc_now()
            doc_id = "doc_low_all"
            text = "附注：复杂情况下可结合骨髓穿刺或腰椎穿刺辅助排查。"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (doc_id, "sparse.md", "散落记录", "text/markdown", "parsed", "sparse.md", now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("chunk_sparse", doc_id, "散落记录", text, 1, "sparse", 0, "{}", now),
                )

            template = service.save_template(
                name="检验项目模板",
                template_type="knowledge",
                payload={
                    "comment": "检验",
                    "item_key": "examName",
                    "properties": [
                        {"id": "examName", "label": "检验名称"},
                        {"id": "sample", "label": "标本类型"},
                        {"id": "refRange", "label": "参考范围"},
                        {"id": "method", "label": "检查方法"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "clinical_sig", "label": "临床意义"},
                    ],
                },
            )

            async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                return json.dumps({"items": [{"name": "骨髓穿刺"}, {"name": "腰椎穿刺"}]}, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]

            res = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=template["id"],
                graph_template_id=None,
                knowledge_type="2",
            )

            self.assertEqual(res["status"], "success")
            self.assertEqual(res["knowledge_count"], 0)

            with service.db.connect() as conn:
                job = conn.execute("SELECT status, message FROM knowledge_extraction_jobs WHERE doc_id = ?", (doc_id,)).fetchone()
            self.assertEqual(job["status"], "success")
            self.assertIn("无合格条目", job["message"])

    async def test_dynamic_sys_config_overrides_and_core_only_mode(self):
        """Verify dynamic config from sys_configs overrides defaults and core_only prompt is selected."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            service.sys_config.save_configs_batch({
                "llm_entity_identify_mode": "core_only",
                "llm_min_evidence_coverage": "0.75",
                "llm_retrieval_group_fields": "3",
            })

            # Check _get_config values
            self.assertEqual(service._get_config("llm_entity_identify_mode"), "core_only")
            self.assertEqual(service._get_config("llm_min_evidence_coverage"), 0.75)
            self.assertEqual(service._get_config("llm_retrieval_group_fields"), 3)

            # Test prompt in _identify_entities contains core entity prompt
            captured_prompts: list[tuple[str, str]] = []
            async def fake_identify_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                captured_prompts.append((system, user))
                return json.dumps({"items": [{"name": "高血压"}]}, ensure_ascii=False)

            service.llm._chat = fake_identify_chat  # type: ignore[method-assign]
            chunks = [{"content": "高血压指南", "section_title": "概述", "page_no": 1, "chunk_index": 0}]
            retriever = EvidenceRetriever(chunks)
            spec = {"properties": [{"id": "disease_name", "label": "疾病名称"}]}

            entities = await service._identify_entities(retriever, spec, "disease_name", "fake-model")
            self.assertEqual(len(entities), 1)
            self.assertEqual(entities[0]["name"], "高血压")
            self.assertTrue(any("主要对象进行详细阐述的核心实体" in s for s, u in captured_prompts))
            self.assertTrue(any("重点阐述的核心「疾病名称」主体名称" in u for s, u in captured_prompts))


class SynonymEntityMergeTest(unittest.IsolatedAsyncioTestCase):
    """抽取期同义归并：严格同义合并到主名称，层级词不合并，模型幻觉丢弃。"""

    def make_service(self, root: Path) -> KnowledgeCenterService:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        return KnowledgeCenterService(Database(settings.sqlite_path), settings)

    async def test_strict_synonyms_merged_to_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))

            async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                self.assertIn("同义归并", user)
                self.assertIn("不得合并", system)
                return json.dumps({
                    "groups": [{
                        "label": "Disease",
                        "canonical": "STEMI",
                        "aliases": ["急性ST段抬高型心肌梗死"],
                    }],
                }, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = [
                {"name": "STEMI", "label": "Disease", "evidence": "STEMI 溶栓", "mentions": 134},
                {"name": "急性ST段抬高型心肌梗死", "label": "Disease", "evidence": "急性ST段抬高型心肌梗死患者", "mentions": 4},
                {"name": "心肌梗死", "label": "Disease", "evidence": "心肌梗死", "mentions": 46},
            ]
            service._graph_entity_info = {
                ("Disease", n["name"]): dict(n) for n in entities
            }
            merged = await service._merge_synonym_entities("doc_x", entities, "m")
            names = [e["name"] for e in merged]
            self.assertEqual(names, ["STEMI", "心肌梗死"], "层级词心肌梗死保留，全称并入 STEMI")
            stemi = next(e for e in merged if e["name"] == "STEMI")
            self.assertEqual(stemi["merged_aliases"], ["急性ST段抬高型心肌梗死"])

    async def test_hallucinated_names_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))

            async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
                return json.dumps({
                    "groups": [{
                        "label": "Disease",
                        "canonical": "STEMI",
                        "aliases": ["不存在的病"],
                    }],
                }, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = [
                {"name": "STEMI", "label": "Disease", "evidence": "x", "mentions": 3},
                {"name": "心肌梗死", "label": "Disease", "evidence": "y", "mentions": 2},
            ]
            merged = await service._merge_synonym_entities("doc_x", entities, "m")
            self.assertEqual([e["name"] for e in merged], ["STEMI", "心肌梗死"], "幻觉别名整组丢弃")

    async def test_disabled_by_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            service.sys_config.save_configs_batch({"graph_auto_merge_enabled": False})
            entities = [
                {"name": "STEMI", "label": "Disease", "evidence": "x", "mentions": 3},
                {"name": "心肌梗死", "label": "Disease", "evidence": "y", "mentions": 2},
            ]
            merged = await service._merge_synonym_entities("doc_x", entities, "m")
            self.assertEqual(len(merged), 2)

if __name__ == "__main__":
    unittest.main()

