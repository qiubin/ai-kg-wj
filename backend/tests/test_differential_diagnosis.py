# -*- coding: utf-8 -*-
"""鉴别诊断图谱契约、防污染抽取、质量闸与业务库浅同步回归测试。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.business_sync_service import BusinessSyncService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.templating.v3_graph_schema import DIFFERENTIAL_RELATION_CODE, make_differential_rel


def _make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
        neo4j_uri="",
        neo4j_user="",
        neo4j_password="",
    )
    settings.ensure_dirs()
    return settings


def _seed_doc(db: Database, doc_id: str, title: str, chunks: list[tuple[str, str]]) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, 'text/markdown', 'parsed', 'doc.md', ?, ?)",
            (doc_id, f"{title}.md", title, now, now),
        )
        for idx, (sec, body) in enumerate(chunks):
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"chk_{doc_id}_{idx}",
                    doc_id,
                    title,
                    body,
                    idx + 1,
                    sec,
                    idx,
                    json.dumps({"section_title": sec, "page_no": idx + 1}, ensure_ascii=False),
                    now,
                ),
            )


def _seed_icd10_dict(db: Database, pairs: list[tuple[str, str, str]]) -> None:
    from app.services.dict_matcher import invalidate_dict_matcher

    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
            "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
            "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
            "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
            "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        for _bid, code, name in pairs:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES (?, ?, ?, '[]', 'disease', ?, ?)",
                (f"dt_{code}", code, name, now, now),
            )
    invalidate_dict_matcher(db)


class _StubLLM:
    def __init__(self, response_text: str):
        self.response_text = response_text
        self.calls: list[dict] = []

    def light_model(self) -> str:
        return "fake-light"

    async def _chat(self, prompt: str, **kwargs) -> str:
        self.calls.append({"prompt": prompt, **kwargs})
        return self.response_text


class DifferentialTemplateMigrationTest(unittest.TestCase):
    def test_tpl_biz_disease_migration_adds_differential_and_preserves_disease_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc1 = KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                payload = {
                    "node_classes": [
                        {"classCode": "Disease", "className": "疾病", "properties": [{"code": "icd10", "name": "ICD10"}]}
                    ],
                    "relation_templates": [
                        {"relationCode": "HAS_SYMPTOM", "relationName": "症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"}
                    ],
                }
                conn.execute(
                    "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                    "VALUES ('tpl_biz_Disease', '疾病', 'graph', ?, ?, ?)",
                    (json.dumps(payload, ensure_ascii=False), now, now),
                )

            svc2 = KnowledgeCenterService(db, settings, run_schema=False)
            svc2._ensure_tables()
            tpl = svc2.get_template("tpl_biz_Disease")
            rel_codes = [r.get("relationCode") for r in tpl["payload"]["relation_templates"]]
            self.assertIn(DIFFERENTIAL_RELATION_CODE, rel_codes)
            # 自反边 Disease -> Disease 不能把 Disease 消除出根类集合
            self.assertIn("Disease", svc2._graph_root_classes(tpl["payload"]["relation_templates"]))

            diff_rt = next(
                r for r in tpl["payload"]["relation_templates"]
                if r.get("relationCode") == DIFFERENTIAL_RELATION_CODE
            )
            prop_codes = [p["code"] for p in diff_rt.get("rel_properties") or []]
            self.assertEqual(
                prop_codes,
                ["priority", "overlap_points", "diff_points", "key_tests", "evidence_text", "source_name"],
            )


class DifferentialExtractionAndGatesTest(unittest.IsolatedAsyncioTestCase):
    async def test_uncoded_named_differential_keeps_source_without_activation(self):
        from app.services.rule_coverage import unused_evidence
        from app.services.rule_generation_service import RuleGenerationService

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            root = "急性ST段抬高型心肌梗死"
            _seed_icd10_dict(db, [("root", "I21.300x004", root)])
            quote = "出现撕裂样胸痛时，必须在排除主动脉夹层后方可启动治疗。"
            _seed_doc(db, "guide", "指南", [("鉴别诊断", quote)])
            parsed = {
                "_document_text": quote,
                "nodes": [{"label": "Disease", "name": root, "properties": {"icd10": "I21.300x004"}},
                          {"label": "Disease", "name": "主动脉夹层", "_differential_ref": True, "properties": {}}],
                "relationships": [{"start": root, "end": "主动脉夹层", "type": DIFFERENTIAL_RELATION_CODE,
                                   "evidence": quote, "properties": {"diff_points": "撕裂样胸痛", "evidence_text": quote}}],
            }
            service._persist_graph("guide", parsed,
                                   [{"classCode": "Disease", "properties": [{"code": "icd10"}]}],
                                   [make_differential_rel()])
            rules = RuleGenerationService(db)
            item, = unused_evidence(rules, "I21.300x004", "differential")
            self.assertTrue(item["urgent"])
            self.assertEqual(item["status"], "pending")
            self.assertIn("编码", item["reason"])
            self.assertEqual(item["sources"][0]["quote"], quote)
            with self.assertRaisesRegex(ValueError, "标准编码"):
                service.update_kg_relationship(item["edge_id"], status="active", clear_review_flags=True)
            self.assertEqual(unused_evidence(rules, "other", "differential"), [])
            self.assertEqual((await rules._generate_differential(disease_code="I21.300x004"))["created"], 0)

    async def test_extract_differential_creates_lightweight_ref_and_scopes_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            service._graph_entity_info = {}
            payload = {
                "items": [
                    {
                        "source_disease": "急性ST段抬高型心肌梗死",
                        "target_disease": "主动脉夹层",
                        "priority": "MUST_RULE_OUT",
                        "overlap_points": "急性胸痛",
                        "diff_points": "撕裂样剧痛向背部放射，双侧血压不对称",
                        "key_tests": "主动脉CTA",
                        "evidence_text": "急性ST段抬高型心肌梗死表现为急性剧烈胸痛，需与主动脉夹层相鉴别，主动脉CTA可明确诊断。",
                        "source_name": "鉴别诊断",
                    },
                    {
                        "source_disease": "急性ST段抬高型心肌梗死",
                        "target_disease": "急性ST段抬高型心肌梗死",
                        "priority": "COMMON",
                        "diff_points": "自环应被丢弃",
                        "evidence_text": "应与自身鉴别",
                    },
                ]
            }
            service.llm = _StubLLM(json.dumps(payload, ensure_ascii=False))
            chunks = [
                {"section_title": "诊断", "content": "急性ST段抬高型心肌梗死典型表现为胸痛。"},
                {"section_title": "鉴别诊断", "content": "急性ST段抬高型心肌梗死表现为急性剧烈胸痛，需与主动脉夹层相鉴别，主动脉CTA可明确诊断。"},
            ]
            merged = {
                "nodes": [
                    {"label": "Disease", "name": "急性ST段抬高型心肌梗死", "properties": {"icd10": "I21.300x004"}},
                    {"label": "Disease", "name": "肥厚型心肌病", "properties": {"icd10": "I42.200"}},
                ],
                "relationships": [],
            }
            rel_templates = [make_differential_rel()]
            added = await service._extract_differential_relations(
                merged,
                chunks,
                rel_templates,
                "fake-model",
                focus_ctx={"names": {"急性st段抬高型心肌梗死"}, "codes": set()},
            )
            self.assertEqual(added, 1)
            ref_node = next(n for n in merged["nodes"] if n["name"] == "主动脉夹层")
            self.assertTrue(ref_node.get("_differential_ref"))
            self.assertEqual(ref_node["properties"], {})
            self.assertEqual(len(merged["relationships"]), 1)
            edge = merged["relationships"][0]
            self.assertEqual(edge["type"], DIFFERENTIAL_RELATION_CODE)
            self.assertEqual(edge["properties"]["priority"], "MUST_RULE_OUT")

            # _scope_focused_graph 保留聚焦病 -> 鉴别病，不把目标疾病的其它边拉进来
            merged["relationships"].append(
                {
                    "start": "主动脉夹层",
                    "type": "RECOMMEND_CHECK",
                    "end": "主动脉CTA",
                    "evidence": "急性ST段抬高型心肌梗死表现为急性剧烈胸痛，需与主动脉夹层相鉴别，主动脉CTA可明确诊断。",
                }
            )
            merged["nodes"].append({"label": "Check", "name": "主动脉CTA", "properties": {}})
            scoped = service._scope_focused_graph(
                merged, chunks, {"names": {"急性st段抬高型心肌梗死"}, "codes": set()},
            )
            scoped_types = [r["type"] for r in scoped["relationships"]]
            self.assertEqual(scoped_types, [DIFFERENTIAL_RELATION_CODE])

    async def test_persist_anti_pollution_and_differential_quality_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            _seed_icd10_dict(db, [
                ("B_STEMI", "I21.300x004", "急性ST段抬高型心肌梗死"),
                ("B_AD", "I71.000", "主动脉夹层"),
                ("B_PE", "I26.900", "肺栓塞"),
            ])
            ad_text = "主动脉夹层CTA可见真假双腔征，需急诊处理。"
            stemi_text = "急性ST段抬高型心肌梗死典型胸痛需与主动脉夹层鉴别，撕裂样痛向背部放射，行主动脉CTA排查。\n\n亦应与肺栓塞鉴别。"
            _seed_doc(
                db,
                "doc_ad",
                "主动脉夹层指南2024",
                [("诊断标准", ad_text)],
            )
            _seed_doc(
                db,
                "doc_stemi",
                "STEMI指南2024",
                [
                    ("诊断与鉴别诊断", "急性ST段抬高型心肌梗死典型胸痛需与主动脉夹层鉴别，撕裂样痛向背部放射，行主动脉CTA排查。"),
                    ("鉴别补充", "亦应与肺栓塞鉴别。"),
                ],
            )
            node_classes = [
                {
                    "classCode": "Disease",
                    "className": "疾病",
                    "properties": [
                        {"code": "icd10", "name": "ICD10"},
                        {"code": "diagnosticCriteria", "name": "诊断依据"},
                    ],
                },
                {"classCode": "Symptom", "className": "症状", "properties": []},
            ]
            rel_templates = [
                {"relationCode": "HAS_SYMPTOM", "relationName": "症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
                make_differential_rel(),
            ]

            # 1) 先抽取并激活「主动脉夹层」的独立指南知识
            ad_parsed = {
                "_document_text": ad_text,
                "nodes": [
                    {
                        "label": "Disease",
                        "name": "主动脉夹层",
                        "properties": {"diagnosticCriteria": "主动脉CTA可见真假双腔征"},
                    },
                    {"label": "Symptom", "name": "撕裂样痛", "properties": {}},
                ],
                "relationships": [
                    {
                        "start": "主动脉夹层",
                        "type": "HAS_SYMPTOM",
                        "end": "撕裂样痛",
                        "evidence": "主动脉夹层CTA可见真假双腔征，需急诊处理。",
                    }
                ],
            }
            service._persist_graph(
                "doc_ad", ad_parsed, node_classes, rel_templates,
                entity_info={("Disease", "主动脉夹层"): {"evidence": "主动脉夹层CTA可见真假双腔征", "section": "诊断标准"}},
            )
            with db.connect() as conn:
                conn.execute("UPDATE kg_nodes SET ai_verdict = 'approve', reviewed_by = 'human' WHERE name = '主动脉夹层'")

            # 2) 再在 STEMI 文档里把「主动脉夹层」作为 _differential_ref 引用 + 多重质量闸检验
            stemi_parsed = {
                "_document_text": stemi_text,
                "nodes": [
                    {"label": "Disease", "name": "急性ST段抬高型心肌梗死", "properties": {"diagnosticCriteria": "ST段弓背向上抬高"}},
                    {"label": "Disease", "name": "主动脉夹层", "properties": {}, "_differential_ref": True},
                    {"label": "Disease", "name": "肺栓塞", "properties": {}, "_differential_ref": True},
                    {"label": "Disease", "name": "未编码罕见病", "properties": {}, "_differential_ref": True},
                ],
                "relationships": [
                    # 合规高危必排边 -> active
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "type": DIFFERENTIAL_RELATION_CODE,
                        "end": "主动脉夹层",
                        "evidence": "典型胸痛需与主动脉夹层鉴别，撕裂样痛向背部放射，行主动脉CTA排查。",
                        "properties": {
                            "priority": "MUST_RULE_OUT",
                            "overlap_points": "胸痛",
                            "diff_points": "撕裂样痛向背部放射",
                            "key_tests": "主动脉CTA",
                            "evidence_text": "典型胸痛需与主动脉夹层鉴别，撕裂样痛向背部放射，行主动脉CTA排查。",
                            "source_name": "诊断与鉴别诊断",
                        },
                    },
                    # 缺鉴别要点与检查 -> pending (diff_no_key_points)
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "type": DIFFERENTIAL_RELATION_CODE,
                        "end": "肺栓塞",
                        "evidence": "亦应与肺栓塞鉴别。",
                        "properties": {
                            "priority": "COMMON",
                            "evidence_text": "亦应与肺栓塞鉴别。",
                        },
                    },
                    # 终点缺标准码 -> pending (diff_endpoint_no_code)
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "type": DIFFERENTIAL_RELATION_CODE,
                        "end": "未编码罕见病",
                        "evidence": "典型胸痛需与主动脉夹层鉴别",
                        "properties": {
                            "priority": "COMMON",
                            "diff_points": "临床表现鉴别",
                            "evidence_text": "典型胸痛需与主动脉夹层鉴别",
                        },
                    },
                    # 自环 -> rejected (diff_self_loop)
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "type": DIFFERENTIAL_RELATION_CODE,
                        "end": "急性ST段抬高型心肌梗死",
                        "evidence": "自环测试",
                        "properties": {"diff_points": "x"},
                    },
                ],
            }
            service.settings.graph_purge_low_score = False
            _, rels = service._persist_graph(
                "doc_stemi", stemi_parsed, node_classes, rel_templates,
                entity_info={
                    ("Disease", "急性ST段抬高型心肌梗死"): {"evidence": "典型胸痛需与主动脉夹层鉴别", "section": "诊断与鉴别诊断"},
                    ("Disease", "主动脉夹层"): {"evidence": "典型胸痛需与主动脉夹层鉴别", "section": "诊断与鉴别诊断"},
                    ("Disease", "肺栓塞"): {"evidence": "亦应与肺栓塞鉴别。", "section": "鉴别补充"},
                    ("Disease", "未编码罕见病"): {"evidence": "典型胸痛需与主动脉夹层鉴别", "section": "诊断与鉴别诊断"},
                },
            )
            by_end = {r["end_node_name"]: r for r in rels}
            self.assertEqual(by_end["主动脉夹层"]["status"], "active")
            # 未通过质量闸的鉴别边直接拒绝，不留 pending 空壳病种
            self.assertEqual(by_end["肺栓塞"]["status"], "rejected")
            self.assertIn("diff_no_key_points", by_end["肺栓塞"]["quality_flags"])
            self.assertEqual(by_end["未编码罕见病"]["status"], "rejected")
            self.assertIn("diff_endpoint_no_code", by_end["未编码罕见病"]["quality_flags"])
            self.assertEqual(by_end["急性ST段抬高型心肌梗死"]["status"], "rejected")
            self.assertIn("diff_self_loop", by_end["急性ST段抬高型心肌梗死"]["quality_flags"])

            # 关键：既有「主动脉夹层」的属性、active 状态、ai_verdict 未被覆盖，也没有误报多文档属性冲突！
            with db.connect() as conn:
                ad_row = dict(conn.execute("SELECT * FROM kg_nodes WHERE name = '主动脉夹层'").fetchone())
                self.assertEqual(ad_row["status"], "active")
                self.assertEqual(ad_row["ai_verdict"], "approve")
                self.assertEqual(json.loads(ad_row["properties_json"])["diagnosticCriteria"], "主动脉CTA可见真假双腔征")
                self.assertEqual(json.loads(ad_row["conflicts_json"]), {})
                # 未编码空壳鉴别病种被联动清理（rejected），不再留在 pending 队列
                pe_rel = dict(conn.execute("SELECT status FROM kg_relationships WHERE end_node_name = '肺栓塞'").fetchone())
                self.assertEqual(pe_rel["status"], "rejected")
                uncoded_node = dict(conn.execute("SELECT status FROM kg_nodes WHERE name = '未编码罕见病'").fetchone())
                self.assertEqual(uncoded_node["status"], "rejected")


class DifferentialShallowSyncTest(unittest.TestCase):
    def test_single_disease_sync_handles_shallow_differential_target_and_flat_props(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            sync_svc = BusinessSyncService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                    "VALUES ('doc-1', 'stemi.md', 'STEMI指南2024', 'text/markdown', 'parsed', 'stemi.md', ?, ?)",
                    (now, now),
                )
                for nid, label, name, code in (
                    ("d_stemi", "Disease", "急性ST段抬高型心肌梗死", "I21.300x004"),
                    ("d_ad", "Disease", "主动脉夹层", "I71.000"),
                    ("d_other", "Disease", "其他合并病", "I10"),
                    ("s_chest", "Symptom", "胸痛", ""),
                    ("chk_ad", "Check", "主动脉CTA", ""),
                ):
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, properties_json, status, created_at, updated_at) "
                        "VALUES (?, 'doc-1', ?, ?, '', ?, ?, '{}', 'active', ?, ?)",
                        (nid, label, name, "ICD10_DICT" if label == "Disease" else "", code, now, now),
                    )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_diff', 'doc-1', 'd_stemi', '急性ST段抬高型心肌梗死', 'd_ad', '主动脉夹层', "
                    "'DISEASE_HAS_DIFFERENTIAL', '鉴别诊断', ?, 'active', ?, ?)",
                    (
                        json.dumps({
                            "priority": "MUST_RULE_OUT",
                            "overlap_points": "胸痛",
                            "diff_points": "撕裂样痛向背部放射",
                            "key_tests": "主动脉CTA",
                            "evidence_text": "急性胸痛需首先排除主动脉夹层。",
                        }, ensure_ascii=False),
                        now, now,
                    ),
                )
                # 目标疾病自己的出边不应被单病同步拖进来
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_ad_chk', 'doc-1', 'd_ad', '主动脉夹层', 'chk_ad', '主动脉CTA', "
                    "'RECOMMEND_CHECK', '检查', '{}', 'active', ?, ?)",
                    (now, now),
                )
                # 非鉴别边的 Disease -> Disease 仍然拦截
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_comorb', 'doc-1', 'd_stemi', '急性ST段抬高型心肌梗死', 'd_other', '其他合并病', "
                    "'related_to', '关联', '{}', 'active', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_sym', 'doc-1', 'd_stemi', '急性ST段抬高型心肌梗死', 's_chest', '胸痛', "
                    "'HAS_SYMPTOM', '症状', '{}', 'active', ?, ?)",
                    (now, now),
                )

            nodes, rels = sync_svc._load_graph_data(["d_stemi"], None)
            node_ids = {n["id"] for n in nodes}
            rel_ids = {r["id"] for r in rels}
            self.assertEqual(node_ids, {"d_stemi", "d_ad", "s_chest"})
            self.assertEqual(rel_ids, {"r_diff", "r_sym"})
            ad_loaded = next(n for n in nodes if n["id"] == "d_ad")
            self.assertTrue(ad_loaded.get("_shallow_ref"))

            # 平铺边属性契约（不含嵌套 source/evidence 对象）
            rel_props = json.loads(BusinessSyncService._rel_properties(rels[0], {"doc-1": "STEMI指南2024"}))
            self.assertEqual(rel_props["priority"], "MUST_RULE_OUT")
            self.assertEqual(rel_props["weight"], 100)
            self.assertEqual(rel_props["source_name"], "STEMI指南2024")
            self.assertNotIn("source", rel_props)

            # 同步到业务库时：已存在的 d_ad 节点只复用 bid，绝不执行 UPDATE neo4j_node 覆写其原有属性
            from tests.test_business_sync_service import FakeOracleConn

            # d_stemi: dict lookup -> (B_STEMI, ...), find_neo_node_by_dict -> None,
            #           同名无码兜底 -> None -> INSERT
            # d_ad (_shallow_ref): dict lookup -> (B_AD, ...), find_neo_node_by_dict -> 99002 -> REUSE without UPDATE!
            # s_chest: find_neo_node -> None -> INSERT
            fake_conn = FakeOracleConn(fetchone_results=[
                ("B_STEMI", "急性ST段抬高型心肌梗死"), None, None,
                ("B_AD", "主动脉夹层"), (99002,),
                None,
                None, None,
            ])
            with patch.object(sync_svc, "_connect", return_value=fake_conn):
                res = sync_svc.sync_graph(node_ids=["d_stemi"], include_rules=False)
            self.assertEqual(res["total_nodes"], 3)
            self.assertEqual(res["inserted_relationships"], 2)
            update_node_sqls = [
                (sql, params) for sql, params in fake_conn.cursor_obj.executed
                if sql.startswith("UPDATE zycdss.neo4j_node ")
            ]
            self.assertEqual(update_node_sqls, [])

    def test_shallow_target_without_dict_code_syncs_by_name_instead_of_failing(self):
        """无标准码的鉴别目标（"高血压引起的心肌肥厚"）不再硬拦截：按名称插入最小锚定节点并保留鉴别边。"""
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            sync_svc = BusinessSyncService(db, settings)
            base = {
                "doc_id": "doc-1", "status": "active", "code": "", "dict_code": "",
                "dict_term_code": "", "properties_json": "{}", "evidence_json": "{}",
            }
            nodes = [
                {**base, "id": "d_stemi", "label": "Disease", "name": "急性ST段抬高型心肌梗死",
                 "dict_code": "ICD10_DICT", "dict_term_code": "I21.300x004"},
                {**base, "id": "d_htn_hcm", "label": "Disease", "name": "高血压引起的心肌肥厚",
                 "_shallow_ref": True},
            ]
            rels = [{
                "id": "r_diff", "doc_id": "doc-1", "status": "active",
                "start_node_id": "d_stemi", "start_node_name": "急性ST段抬高型心肌梗死",
                "end_node_id": "d_htn_hcm", "end_node_name": "高血压引起的心肌肥厚",
                "relation_type": "DISEASE_HAS_DIFFERENTIAL", "relation_name": "鉴别诊断",
                "properties_json": "{}", "evidence_json": "{}",
            }]
            from tests.test_business_sync_service import FakeOracleConn

            # d_stemi: 字典命中 (B_STEMI)，按码查重未命中；d_htn_hcm: 无码按名称查重未命中；r_diff: 边查重未命中。
            fake_conn = FakeOracleConn(fetchone_results=[
                ("B_STEMI", "急性ST段抬高型心肌梗死"), None, None, None,
            ])
            with patch.object(sync_svc, "_load_graph_data", return_value=(nodes, rels)), \
                    patch.object(sync_svc, "_connect", return_value=fake_conn):
                res = sync_svc.sync_graph(node_ids=["d_stemi"], include_rules=False)
            self.assertEqual(res["failed"], [])
            self.assertEqual(res["inserted_nodes"], 2)
            self.assertEqual(res["inserted_relationships"], 1)
            node_inserts = [
                params for sql, params in fake_conn.cursor_obj.executed
                if sql.startswith("INSERT INTO zycdss.neo4j_node ")
            ]
            shallow_insert = next(p for p in node_inserts if p[2] == "高血压引起的心肌肥厚")
            self.assertIsNone(shallow_insert[4])  # DICT_ID：无码目标写 NULL，不写空串
            self.assertIsNone(shallow_insert[5])
