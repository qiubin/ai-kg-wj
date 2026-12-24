# -*- coding: utf-8 -*-
"""结构性反证闸回归：边/节点自身与引句、形态自相矛盾时不自动 active。

背景：关系状态此前只由结构合法性决定（类型在模板内 + 方向对），94% 的边
没有任何内容检查。没人审核时这类边会直接进业务库。本文件锁住每道闸的
正例（真错被拦）与反例（正确边不被误杀）——反例全部来自真实数据上
逐条核实过的误杀。
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService

NODE_CLASSES = [
    {"classCode": "Disease", "className": "疾病", "properties": []},
    {"classCode": "Complication", "className": "并发症", "properties": []},
    {"classCode": "Symptom", "className": "症状", "properties": []},
    {"classCode": "Drug", "className": "药品", "properties": []},
    {"classCode": "PopulationStratum", "className": "人群分层", "properties": []},
    {"classCode": "TREATMENT_PALN", "className": "治疗方案", "properties": []},
]

RELATION_TEMPLATES = [
    {"relationCode": "DISEASE_HAS_COMPLICATION", "relationName": "并发症",
     "sourceClassCode": "Disease", "targetClassCode": "Complication"},
    {"relationCode": "HAS_SYMPTOM", "relationName": "症状",
     "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
    {"relationCode": "HAS_DRUG", "relationName": "用药",
     "sourceClassCode": "Disease", "targetClassCode": "Drug"},
    {"relationCode": "DISEASE_HAS_INDICATED_DRUG", "relationName": "推荐用药",
     "sourceClassCode": "Disease", "targetClassCode": "Drug"},
    {"relationCode": "TREATMENT_PALN_HAS_DRUG", "relationName": "方案用药",
     "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Drug"},
    {"relationCode": "DISEASE_HAS_TREATMENT_PALN", "relationName": "治疗方案",
     "sourceClassCode": "Disease", "targetClassCode": "TREATMENT_PALN"},
    {"relationCode": "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM", "relationName": "禁忌人群",
     "sourceClassCode": "Drug", "targetClassCode": "PopulationStratum"},
]


def _settings(root: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    return settings


class CounterEvidenceGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = _settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        self.service = KnowledgeCenterService(self.db, self.settings)

    def tearDown(self):
        self._tmp.cleanup()

    def _persist(self, doc_id, nodes, relationships):
        return self.service._persist_graph(
            doc_id, {"nodes": nodes, "relationships": relationships},
            NODE_CLASSES, RELATION_TEMPLATES,
        )

    # ── 闸：裸标题 / 勾选框引句 ────────────────────────────────────────

    def test_bare_heading_quotes_go_pending_without_touching_sibling_edges(self):
        # 同一终点既有裸标题引句的边、又有正常引句的边：闸只降前者。
        # 真实数据里这些节点都有别的 active 边，孤立节点被拒是另一条策略的事。
        nodes = [
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
            {"label": "TREATMENT_PALN", "name": "溶栓结果评估"},
            {"label": "TREATMENT_PALN", "name": "再灌注治疗"},
        ]
        rels = [
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_TREATMENT_PALN",
             "end": "再灌注治疗", "evidence": "2、再灌注治疗"},
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_TREATMENT_PALN",
             "end": "再灌注治疗", "evidence": "STEMI 患者应在时间窗内接受再灌注治疗以挽救濒死心肌。"},
        ]
        # 两条边同类型同端点：模型对同一关系给了两条引句时各算一条。裸标题那条
        # 降 pending，正常引句那条保持 active——闸只动有反证的那条。
        _, relationships = self._persist("doc_heading", nodes, rels)
        for r in relationships:
            if "quote_not_sentence" in r["quality_flags"]:
                self.assertEqual(r["status"], "pending")
            else:
                self.assertEqual(r["status"], "active")
        self.assertEqual(sum("quote_not_sentence" in r["quality_flags"] for r in relationships), 1)
        # 判据本身：裸标题 / 带序号短标题算，完整句子不算
        self.assertTrue(self.service._is_heading_like_quote("4.6 溶栓结果评估"))
        self.assertTrue(self.service._is_heading_like_quote("第一部分：溶栓治疗"))
        self.assertFalse(self.service._is_heading_like_quote("STEMI 患者应在时间窗内接受再灌注治疗。"))

    def test_checkbox_row_quote_goes_pending(self):
        nodes = [
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
            {"label": "Drug", "name": "华法林钠"},
        ]
        rels = [{"start": "急性ST段抬高型心肌梗死", "type": "HAS_DRUG", "end": "华法林钠",
                 "evidence": "(17)正在使用抗凝药物(服用华法林但INR<1.7除外)\t是 □ 否□"}]
        nodes_out, relationships = self._persist("doc_checkbox", nodes, rels)
        edge = relationships[0]
        self.assertIn("quote_not_sentence", edge["quality_flags"])
        # 反证 pending 边的端点豁免于"未挂接即删除"：边与节点都保留为 pending，
        # 留在审核队列里等人看——勾选框引句不支撑关系，但药与关系本身可能成立。
        self.assertEqual(edge["status"], "pending")
        self.assertEqual({n["name"]: n["status"] for n in nodes_out}["华法林钠"], "pending")

    def test_dosage_table_row_quote_is_not_treated_as_heading(self):
        """剂量表一行是完整用药陈述：含制表符但不得被当成裸标题误杀。"""
        nodes = [
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
            {"label": "Drug", "name": "依诺肝素钠"},
        ]
        rels = [{"start": "急性ST段抬高型心肌梗死", "type": "HAS_DRUG", "end": "依诺肝素钠",
                 "evidence": "依诺肝素\t皮下注射1 mg/kg,2次/d;"}]
        _, relationships = self._persist("doc_table_row", nodes, rels)
        self.assertEqual(relationships[0]["status"], "active")
        self.assertNotIn("quote_not_sentence", relationships[0]["quality_flags"])

    # ── 闸：用药边终点是非药物 ─────────────────────────────────────────

    def test_drug_edge_to_solvent_or_biochemical_is_kept_out_of_graph(self):
        nodes = [
            {"label": "TREATMENT_PALN", "name": "溶栓治疗"},
            {"label": "TREATMENT_PALN", "name": "抗血小板、抗凝治疗"},
            {"label": "Drug", "name": "注射用水"},
            {"label": "Drug", "name": "凝血酶"},
            {"label": "Drug", "name": "替格瑞洛片"},
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
        ]
        rels = [
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_TREATMENT_PALN",
             "end": "溶栓治疗", "evidence": "STEMI 患者应尽早给予溶栓治疗。"},
            {"start": "溶栓治疗", "type": "TREATMENT_PALN_HAS_DRUG", "end": "注射用水",
             "evidence": "rhTNKtPA 用注射用水3 ml稀释后静脉推注。"},
            {"start": "溶栓治疗", "type": "TREATMENT_PALN_HAS_DRUG", "end": "凝血酶",
             "evidence": "凝血酶在血栓形成过程中发挥了关键作用。"},
            {"start": "溶栓治疗", "type": "TREATMENT_PALN_HAS_DRUG", "end": "替格瑞洛片",
             "evidence": "推荐使用替格瑞洛180 mg负荷剂量。"},
        ]
        nodes_out, relationships = self._persist("doc_nondrug", nodes, rels)
        by_end = {r["end_node_name"]: r for r in relationships}
        for name in ("注射用水", "凝血酶"):
            self.assertIn("drug_edge_non_drug_target", by_end[name]["quality_flags"], name)
        self.assertEqual(by_end["替格瑞洛片"]["status"], "active")
        self.assertNotIn("drug_edge_non_drug_target", by_end["替格瑞洛片"]["quality_flags"])
        # 非药物节点只被这条边挂着：闸降级后无 active 挂靠，边与节点一起不入图。
        # 一个不该是药的节点（溶剂/生化物质）不该留在图里，也不该进审核队列。
        by_name = {n["name"]: n for n in nodes_out}
        for name in ("注射用水", "凝血酶"):
            self.assertEqual(by_end[name]["status"], "rejected", name)
            self.assertEqual(by_name[name]["status"], "rejected", name)
        self.assertEqual(by_name["替格瑞洛片"]["status"], "active")


    # ── 闸：用药边引句里的显式对比否定 ──────────────────────────────────

    def test_drug_negated_by_explicit_contrast_goes_pending(self):
        # "而不是 Y"：否定词后紧跟的就是被否定的药。节点名带剂型/盐基后缀、
        # 引句只有通用名，靠归一化对上。关系真实存在只是极性反了，所以边和
        # 节点都保留为 pending（不删），等人确认后改成 CONTRAINDICATED。
        nodes = [
            {"label": "TREATMENT_PALN", "name": "溶栓治疗"},
            {"label": "Drug", "name": "磺达肝癸钠注射液"},
        ]
        rels = [{"start": "溶栓治疗", "type": "TREATMENT_PALN_HAS_DRUG", "end": "磺达肝癸钠注射液",
                 "evidence": "STEMI 早期救治中应首选普通肝素抗凝，而不是磺达肝癸钠进行溶栓治疗的抗凝。"}]
        nodes_out, relationships = self._persist("doc_contrast", nodes, rels)
        self.assertEqual(relationships[0]["status"], "pending")
        self.assertIn("drug_edge_negated_in_quote", relationships[0]["quality_flags"])
        self.assertEqual({n["name"]: n for n in nodes_out}["磺达肝癸钠注射液"]["status"], "pending")

    def test_negation_about_another_drug_is_not_a_false_positive(self):
        """否定词说的是别的药时不得误杀（实测分句级判定误杀 3/5）。"""
        nodes = [
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
            {"label": "Drug", "name": "氨甲环酸"},
            {"label": "Drug", "name": "阿司匹林"},
        ]
        rels = [
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "氨甲环酸",
             "evidence": "当冷沉淀存在禁忌证或不能及时获得时，建议使用抗纤维蛋白溶解药氨甲环酸作为替代治疗。"},
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "阿司匹林",
             "properties": {"condition": "无禁忌证"},
             "evidence": "所有AMI患者只要无禁忌证均应立即口服阿司匹林150-300mg。"},
        ]
        _, relationships = self._persist("doc_other_neg", nodes, rels)
        for r in relationships:
            self.assertEqual(r["status"], "active", r["end_node_name"])
            self.assertNotIn("drug_edge_negated_in_quote", r["quality_flags"])

    # ── 闸：禁忌人群边极性反转 ─────────────────────────────────────────

    def test_contra_population_edge_with_recommend_tone_goes_pending(self):
        nodes = [
            {"label": "Drug", "name": "硫酸氢氯吡格雷"},
            {"label": "PopulationStratum", "name": "年龄≤75岁的STEMI患者"},
        ]
        rels = [{"start": "硫酸氢氯吡格雷", "type": "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM",
                 "end": "年龄≤75岁的STEMI患者",
                 "evidence": "对于年龄≤75岁的STEMI患者，溶栓前应尽早给予氯吡格雷负荷剂量300 mg。"}]
        nodes_out, relationships = self._persist("doc_polarity", nodes, rels)
        self.assertEqual(relationships[0]["status"], "pending")
        self.assertIn("polarity_reversed_in_quote", relationships[0]["quality_flags"])
        # 人群节点只被这条反转的边挂着：边降 pending 后节点同样保留 pending
        # （反证 pending 边的端点豁免于"未挂接即删除"），等人把极性改对。
        self.assertEqual({n["name"]: n for n in nodes_out}["年龄≤75岁的STEMI患者"]["status"], "pending")

    def test_true_contra_population_edge_stays_active(self):
        nodes = [
            {"label": "Drug", "name": "盐酸普罗帕酮"},
            {"label": "PopulationStratum", "name": "HCM合并房颤"},
        ]
        rels = [{"start": "盐酸普罗帕酮", "type": "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM",
                 "end": "HCM合并房颤",
                 "evidence": "一般情况下心律平禁用，该药可能使房颤转为房扑，引发急性恶性血流动力学改变。"}]
        _, relationships = self._persist("doc_true_contra", nodes, rels)
        self.assertEqual(relationships[0]["status"], "active")
        self.assertNotIn("polarity_reversed_in_quote", relationships[0]["quality_flags"])

    # ── 闸：并列短语节点 ──────────────────────────────────────────────

    def test_multi_item_node_is_rejected_but_plan_containers_are_exempt(self):
        nodes = [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "Complication", "name": "餐后心绞痛、呼吸困难、晕厥"},
            {"label": "TREATMENT_PALN", "name": "抗血小板、抗凝治疗"},
        ]
        rels = [
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "餐后心绞痛、呼吸困难、晕厥",
             "evidence": "进食后会引起梗阻性HCM患者发生心绞痛、呼吸困难、偶发晕厥等症状。"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_TREATMENT_PALN", "end": "抗血小板、抗凝治疗",
             "evidence": "STEMMI 患者应接受抗血小板、抗凝治疗。"},
        ]
        nodes_out, relationships = self._persist("doc_multi", nodes, rels)
        by_name = {n["name"]: n for n in nodes_out}
        self.assertEqual(by_name["餐后心绞痛、呼吸困难、晕厥"]["status"], "rejected")
        self.assertIn("multi_item_node", by_name["餐后心绞痛、呼吸困难、晕厥"]["quality_flags"])
        # 治疗方案容器类允许列举，不受此闸影响
        self.assertEqual(by_name["抗血小板、抗凝治疗"]["status"], "active")
        self.assertNotIn("multi_item_node", by_name["抗血小板、抗凝治疗"]["quality_flags"])

    # ── 闸：症状被标成并发症 → 改标 Symptom，边跟着改型 ─────────────────

    def test_symptom_coded_complication_is_relabeled_to_symptom(self):
        """带 R 码（非急危重症白名单）的并发症节点改标症状，边从并发症改成症状。"""
        # 预置字典：晕厥 是 ICD-10 R 码症状；心原性休克 R57 在白名单内
        now_rows = [
            ("R55.x00x001", "晕厥", "disease"),
            ("R57.000", "心源性休克", "disease"),
            ("I49.001", "心室颤动", "disease"),
        ]
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "business_id TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}')"
            )
            for code, term, cat in now_rows:
                conn.execute(
                    "INSERT OR REPLACE INTO nlp_lexicon_terms(id, code, term, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                    (f"lex_{code}", code, term, cat),
                )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dict_bindings ("
                "class_code TEXT PRIMARY KEY, category TEXT NOT NULL, dict_code TEXT NOT NULL DEFAULT '', "
                "dict_table TEXT NOT NULL DEFAULT '', dict_name TEXT NOT NULL DEFAULT '', "
                "dict_seq TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'builtin', "
                "enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            for cls, cat in (("Disease", "disease"), ("Complication", "disease"), ("Symptom", "symptom")):
                conn.execute(
                    "INSERT OR REPLACE INTO dict_bindings(class_code, category, enabled, created_at, updated_at) "
                    "VALUES (?, ?, 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                    (cls, cat),
                )
        from app.services import dict_bindings
        from app.services.dict_matcher import invalidate_dict_matcher

        dict_bindings.invalidate_cache()
        invalidate_dict_matcher(self.db)

        nodes = [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "Complication", "name": "晕厥"},
            {"label": "Complication", "name": "心源性休克"},
            {"label": "Complication", "name": "心室颤动"},
        ]
        rels = [
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "晕厥",
             "evidence": "肥厚型心肌病患者可出现晕厥，甚至猝死。"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "心源性休克",
             "evidence": "肥厚型心肌病合并严重并发症时表现为心原性休克。"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "心室颤动",
             "evidence": "肥厚型心肌病患者可发生心室颤动。"},
        ]
        nodes_out, relationships = self._persist("doc_relabel", nodes, rels)
        by_name = {n["name"]: n for n in nodes_out}
        # R 码症状：改标 Symptom
        self.assertEqual(by_name["晕厥"]["label"], "Symptom")
        self.assertEqual(by_name["晕厥"]["status"], "active")
        # R57 休克在急危重症白名单内：仍是 Complication
        self.assertEqual(by_name["心源性休克"]["label"], "Complication")
        # I 码：不受影响
        self.assertEqual(by_name["心室颤动"]["label"], "Complication")
        rel_by_end = {r["end_node_name"]: r for r in relationships}
        self.assertEqual(rel_by_end["晕厥"]["relation_type"], "HAS_SYMPTOM")
        self.assertEqual(rel_by_end["晕厥"]["status"], "active")
        self.assertEqual(rel_by_end["心源性休克"]["relation_type"], "DISEASE_HAS_COMPLICATION")

    # ── 端到端：干净数据不受影响 ──────────────────────────────────────

    def test_clean_edges_are_untouched(self):
        nodes = [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "Drug", "name": "盐酸维拉帕米片"},
            {"label": "Complication", "name": "心房颤动"},
        ]
        rels = [
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "盐酸维拉帕米片",
             "properties": {"condition": "β受体阻滞剂无效或不耐受"},
             "evidence": "β受体阻滞剂无效或不耐受的患者，可选用非二氢吡啶钙拮抗剂如维拉帕米。"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "心房颤动",
             "evidence": "HCM 患者合并心房颤动时脑卒中风险增加。"},
        ]
        _, relationships = self._persist("doc_clean", nodes, rels)
        for r in relationships:
            self.assertEqual(r["status"], "active", r["end_node_name"])
            self.assertFalse(
                [f for f in r["quality_flags"] if f.endswith(("_in_quote", "_target", "_sentence"))],
                r["quality_flags"],
            )


    # ── 闸：鉴别边的目标是上位/同义概念 ───────────────────────────────

    def _seed_icd10(self, rows):
        """预置 ICD-10 字典与类绑定，让 Disease 节点能挂上标准码。"""
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "business_id TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}')"
            )
            for code, term in rows:
                conn.execute(
                    "INSERT OR REPLACE INTO nlp_lexicon_terms(id, code, term, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'disease', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                    (f"lex_{code}", code, term),
                )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dict_bindings ("
                "class_code TEXT PRIMARY KEY, category TEXT NOT NULL, dict_code TEXT NOT NULL DEFAULT '', "
                "dict_table TEXT NOT NULL DEFAULT '', dict_name TEXT NOT NULL DEFAULT '', "
                "dict_seq TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'builtin', "
                "enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO dict_bindings(class_code, category, enabled, created_at, updated_at) "
                "VALUES ('Disease', 'disease', 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
            )
        from app.services import dict_bindings
        from app.services.dict_matcher import invalidate_dict_matcher

        dict_bindings.invalidate_cache()
        invalidate_dict_matcher(self.db)

    def test_differential_edge_to_parent_concept_goes_pending(self):
        """STEMI 的鉴别病里出现「急性心肌梗死」是把包含关系抽成了鉴别关系。

        STEMI(I21.300) 本就是 AMI(I21.900) 的亚型，不能互为鉴别对象。
        真实鉴别对象（主动脉夹层 I71）不受影响。
        """
        self._seed_icd10([
            ("I21.300x004", "急性ST段抬高型心肌梗死"),
            ("I21.900", "急性心肌梗死"),
            ("I71.000", "主动脉夹层"),
        ])
        templates = RELATION_TEMPLATES + [
            {"relationCode": "DISEASE_HAS_DIFFERENTIAL", "relationName": "鉴别诊断",
             "sourceClassCode": "Disease", "targetClassCode": "Disease",
             "rel_properties": []},
        ]
        nodes = [
            {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
            {"label": "Disease", "name": "急性心肌梗死"},
            {"label": "Disease", "name": "主动脉夹层"},
            {"label": "Symptom", "name": "胸痛"},
        ]
        quote = "STEMI 应与主动脉夹层、急性心包炎等引起的胸痛相鉴别。"
        rels = [
            # 上位概念误抽成鉴别对象 -> 应被父子闸拦下
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_DIFFERENTIAL", "end": "急性心肌梗死",
             "evidence": quote,
             "properties": {"priority": "COMMON", "overlap_points": "胸痛", "diff_points": "梗死部位",
                            "key_tests": "冠脉造影", "evidence_text": quote, "source_name": "鉴别诊断"}},
            # 真实鉴别对象 -> 保持 active
            {"start": "急性ST段抬高型心肌梗死", "type": "DISEASE_HAS_DIFFERENTIAL", "end": "主动脉夹层",
             "evidence": quote,
             "properties": {"priority": "MUST_RULE_OUT", "overlap_points": "胸痛", "diff_points": "撕裂样痛",
                            "key_tests": "主动脉CTA", "evidence_text": quote, "source_name": "鉴别诊断"}},
            # AMI 自己的症状边：真实数据里疾病节点都有各自的边，不是只被鉴别边挂着
            {"start": "急性心肌梗死", "type": "HAS_SYMPTOM", "end": "胸痛",
             "evidence": "急性心肌梗死最常见的症状是持续胸痛。"},
        ]
        # 鉴别边有"引句必须逐字命中原文"的闸：先种文档与切片，让三条引句都能对齐，
        # 这样被拦的只可能是父子闸，而不是对齐失败。
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc_diff_parent', 'stemi.md', 'STEMI 指南', 'text/markdown', 'parsed', 'stemi.md', ?, ?)",
                (now, now),
            )
            for idx, body in enumerate((quote, "急性心肌梗死最常见的症状是持续胸痛。")):
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES (?, 'doc_diff_parent', 'STEMI 指南', ?, ?, '鉴别诊断', ?, '{}', ?)",
                    (f"chk_diff_{idx}", body, idx + 1, idx, now),
                )
        _, persisted_rels = self.service._persist_graph(
            "doc_diff_parent", {"nodes": nodes, "relationships": rels}, NODE_CLASSES, templates,
        )
        by_end = {r["end_node_name"]: r for r in persisted_rels if r["relation_type"] == "DISEASE_HAS_DIFFERENTIAL"}
        self.assertEqual(by_end["急性心肌梗死"]["status"], "rejected")
        self.assertIn("diff_parent_or_self", by_end["急性心肌梗死"]["quality_flags"])
        self.assertEqual(by_end["主动脉夹层"]["status"], "active")
        self.assertNotIn("diff_parent_or_self", by_end["主动脉夹层"]["quality_flags"])
        with self.db.connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = {r["end_node_name"]: dict(r) for r in conn.execute(
                "SELECT end_node_name, status, quality_flags FROM kg_relationships "
                "WHERE relation_type = 'DISEASE_HAS_DIFFERENTIAL'"
            )}
        # 拒掉的父子鉴别边已清理不落库，不留待审噪音
        self.assertNotIn("急性心肌梗死", rows)
        self.assertEqual(rows["主动脉夹层"]["status"], "active")

    # ── 同步闸：带反证标记的 pending 边不参与"同步即确认" ─────────────────

    def _sync_service(self):
        from app.services.business_sync_service import BusinessSyncService

        return BusinessSyncService(self.db, self.settings)

    def test_sync_skips_counter_evidence_pending_edges_even_with_include_pending(self):
        """"同步即确认"会把 pending 边推到业务库并记 reviewed_by='human'。

        被反证闸拦下的边不能走这条路——否则一点按钮它们就以"人工审核通过"
        的身份出去，闸等于没做。干净 pending 边与 active 边不受影响。
        """
        nodes = [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "Drug", "name": "盐酸普罗帕酮"},
            {"label": "Drug", "name": "盐酸维拉帕米片"},
            {"label": "PopulationStratum", "name": "HCM合并房颤"},
        ]
        rels = [
            # 极性反转：禁忌人群边的引句是推荐语气 -> pending + 反证标记
            {"start": "盐酸普罗帕酮", "type": "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM",
             "end": "HCM合并房颤", "evidence": "对于 HCM 合并房颤的患者，应尽早给予普罗帕酮控制心律。"},
            # 干净边
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "盐酸维拉帕米片",
             "properties": {"condition": "β受体阻滞剂无效或不耐受"},
             "evidence": "β受体阻滞剂无效或不耐受的患者，可选用维拉帕米。"},
        ]
        # Sync now also requires a verifiable source for therapeutic claims.
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
                "VALUES ('doc_sync','sync.txt','sync','sync.txt','parsed',?,?)", (now, now))
            conn.execute(
                "INSERT INTO chunks(id,doc_id,doc_title,content,chunk_index,metadata_json,created_at) "
                "VALUES ('sync_chunk','doc_sync','sync',?,0,'{}',?)",
                ("".join(r["evidence"] for r in rels), now))
        self._persist("doc_sync", nodes, rels)
        sync = self._sync_service()
        # 全量同步路径
        _, rels_out = sync._load_graph_data(None, None, include_pending=True)
        types = {r["relation_type"] for r in rels_out}
        self.assertIn("DISEASE_HAS_INDICATED_DRUG", types)
        self.assertNotIn("DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM", types)
        # 按文档同步路径
        _, rels_doc = sync._load_graph_data(None, "doc_sync", include_pending=True)
        self.assertNotIn(
            "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM", {r["relation_type"] for r in rels_doc}
        )
        # include_pending=False 时本来就只取 active，结果一致
        _, rels_active = sync._load_graph_data(None, None, include_pending=False)
        self.assertNotIn(
            "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM", {r["relation_type"] for r in rels_active}
        )
        # 不带反证标记的 pending 边仍可被"同步即确认"带到
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE kg_relationships SET status = 'pending', quality_flags = '[\"basis_no_direction\"]' "
                "WHERE relation_type = 'DISEASE_HAS_INDICATED_DRUG'"
            )
        _, rels_plain_pending = sync._load_graph_data(None, None, include_pending=True)
        self.assertIn("DISEASE_HAS_INDICATED_DRUG", {r["relation_type"] for r in rels_plain_pending})


if __name__ == "__main__":
    unittest.main()
