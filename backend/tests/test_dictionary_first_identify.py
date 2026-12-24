"""字典先行识别（dictionary-first identification）回归测试。

覆盖：
1. DictMatcher.scan_chunks：全文扫描、区间包含剔除、短别名/数字别名去噪、
   ASCII 整词边界、跨字典重名消歧、同别名多码合并、白名单、上下文定位。
2. 本地所见字典（exam_basis）词条进入自动机。
3. _identify_entities_from_dictionary：AI 相关性判断（保留/丢弃/类型回退/未知序号）、
   判断失败时按频次兜底、无字典类回退 LLM 识别、空字典回退全量 LLM 识别、包白名单。
4. 抽取缓存键随字典内容与识别策略变化。
5. 关系候选：依据边类型独立配额。
6. 抽取后字典候选收集真正被执行（asyncio 导入回归）。
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from app.services.dict_matcher import DictMatcher, get_dict_matcher, invalidate_dict_matcher
from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_center_service import KnowledgeCenterService

LEXICON_DDL = (
    "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
    "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
    "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
    "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
    "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
    "business_id TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}')"
)

# (id, code, 标准名, 别名, 字典类别)
TERMS = [
    ("d1", "I10", "高血压", ["高血压病", "HTN"], "disease"),
    ("d2", "I11", "高血压性心脏病", [], "disease"),
    ("d3", "N18", "慢性肾脏病", ["CKD"], "disease"),
    ("d4", "I21", "急性心肌梗死", ["ami", "mi"], "disease"),
    ("d5", "N39", "记录", ["12"], "disease"),           # 纯数字别名必须被忽略
    ("s1", "R51", "高血压", [], "symptom"),             # 与疾病字典重名
    ("s2", "R52", "头晕", [], "symptom"),
    ("dr1", "D1", "苯磺酸氨氯地平片", ["氨氯地平"], "drug"),
    ("dr2", "D2", "替罗非班氯化钠注射液", ["替罗非班"], "drug"),
    ("dr3", "D3", "注射用盐酸替罗非班", ["替罗非班"], "drug"),   # 同别名两个码
    ("l1", "S1", "肌钙蛋白", ["cTn"], "lab_subitem"),
    ("l2", "S2", "钠", ["Na"], "lab_subitem"),          # 两个字母的别名必须被忽略
    ("lb1", "L1", "胆固醇", ["cho"], "lab"),            # ASCII 别名要求整词边界
    ("e1", "st段抬高(弓背向上)", "ST段抬高(弓背向上)", ["ST段抬高"], "exam_basis"),
    ("d6", "I44.7", "左束支传导阻滞", [], "disease"),       # 与本地所见字典同名的疾病
    ("e3", "左束支传导阻滞", "左束支传导阻滞", [], "exam_basis"),
    ("lb2", "L2", "D-二聚体", [], "lab"),                   # 标准名里带连字符
    ("d8", "X12", "Mg", [], "disease"),                     # 两个字母的标准名同样是噪声
]


def seed(db: Database, terms=TERMS) -> None:
    with db.connect() as conn:
        conn.execute(LEXICON_DDL)
        for tid, code, term, syn, cat in terms:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'now', 'now')",
                (tid, code, term, json.dumps(syn, ensure_ascii=False), cat),
            )


def make_settings(root: Path) -> Settings:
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


def chunk(index: int, content: str, section: str = "正文") -> dict:
    return {"content": content, "section_title": section, "page_no": 1, "chunk_index": index}


def by_name(hits, name):
    return [h for h in hits if h.name == name]


class ScanChunksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "scan.db")
        seed(self.db)
        self.matcher = DictMatcher(self.db)

    def tearDown(self):
        invalidate_dict_matcher()
        self.tmp.cleanup()

    def test_standard_and_alias_hits_count_chunks(self):
        hits = self.matcher.scan_chunks([
            chunk(0, "高血压是最常见的慢性病。", "概述"),
            chunk(1, "高血压患者需长期用药。CKD 患者慎用。", "治疗"),
            chunk(2, "高血压合并慢性肾脏病时注意剂量。", "治疗"),
        ])
        hp = by_name(hits, "高血压")
        self.assertEqual(len(hp), 1)
        self.assertEqual(hp[0].category, "disease")
        self.assertEqual(hp[0].code, "I10")
        self.assertEqual(hp[0].mentions, 3)
        self.assertEqual(hp[0].section, "概述")
        self.assertIn("高血压", hp[0].context)
        ckd = by_name(hits, "慢性肾脏病")[0]
        self.assertEqual(ckd.mentions, 2)
        self.assertEqual(ckd.surfaces, {"ckd": 1, "慢性肾脏病": 1})
        self.assertEqual(ckd.name, "慢性肾脏病")   # 标准名在文中出现 → 用标准名

    def test_nested_mention_is_not_counted(self):
        hits = self.matcher.scan_chunks([chunk(0, "高血压性心脏病患者需随访。")])
        self.assertEqual(by_name(hits, "高血压性心脏病")[0].mentions, 1)
        self.assertEqual(by_name(hits, "高血压"), [])

    def test_same_name_in_two_dictionaries_keeps_disease(self):
        hits = self.matcher.scan_chunks([chunk(0, "高血压患者。")])
        self.assertEqual([(h.category, h.code) for h in hits if h.standard_term == "高血压"], [("disease", "I10")])

    def test_alias_with_multiple_codes_merges_into_one_hit(self):
        hits = self.matcher.scan_chunks([chunk(0, "替罗非班注射液静脉泵入。")])
        self.assertEqual(len(hits), 1)
        self.assertEqual(sorted(hits[0].codes), ["D2", "D3"])
        self.assertEqual(hits[0].code, "")            # 多码不自动挂码
        self.assertEqual(hits[0].name, "替罗非班")     # 标准名不在文中 → 用文中写法
        self.assertEqual(hits[0].standard_term, "替罗非班氯化钠注射液")

    def test_surface_form_used_when_standard_name_absent(self):
        hit = self.matcher.scan_chunks([chunk(0, "氨氯地平 5 mg 每日一次。")])[0]
        self.assertEqual((hit.name, hit.standard_term, hit.code), ("氨氯地平", "苯磺酸氨氯地平片", "D1"))

    def test_short_ascii_and_numeric_aliases_are_ignored(self):
        hits = self.matcher.scan_chunks([chunk(0, "MI 与 12 均有；ami 患者需警惕。")])
        self.assertEqual([h.name for h in hits], ["ami"])   # 标准名不在文中 → 用原样写法
        self.assertEqual(hits[0].code, "I21")
        self.assertEqual(hits[0].mentions, 1)

    def test_ascii_alias_requires_word_boundary(self):
        hits = self.matcher.scan_chunks([chunk(0, "cholesterol 水平升高。")])
        self.assertEqual(by_name(hits, "胆固醇"), [])                    # 夹在英文单词里 → 不算命中
        hits = self.matcher.scan_chunks([chunk(0, "CHO 水平升高。")])
        self.assertEqual([(h.name, h.standard_term, h.mentions) for h in hits], [("CHO", "胆固醇", 1)])

    def test_exam_basis_terms_are_scanned(self):
        hits = self.matcher.scan_chunks([chunk(0, "心电图示 ST 段抬高。")])
        self.assertEqual([(h.category, h.code) for h in hits], [("exam_basis", "st段抬高(弓背向上)")])
        linked = self.matcher.match_nodes([{"id": "x", "label": "ExamBasis", "name": "ST段抬高"}], "")["x"]
        self.assertTrue(linked.matched)
        self.assertEqual(linked.term_code, "st段抬高(弓背向上)")

    def test_context_comes_from_the_chunk_of_the_node_name(self):
        hits = self.matcher.scan_chunks([
            chunk(0, "CKD 患者需慎用。", "概述"),
            chunk(1, "合并慢性肾脏病时调整剂量。", "治疗"),
        ])
        hit = by_name(hits, "慢性肾脏病")[0]
        self.assertEqual((hit.name, hit.first_chunk, hit.section), ("慢性肾脏病", 0, "治疗"))
        self.assertIn("慢性肾脏病", hit.context)       # 引句取自标准名所在的切片，不是别名先出现的切片

    def test_noise_separators_inside_a_surface(self):
        hit = by_name(self.matcher.scan_chunks([chunk(0, "D-二聚体 升高。")]), "D-二聚体")[0]
        self.assertIn("D-二聚体", hit.context)

    def test_exam_basis_wins_when_the_name_is_also_a_disease(self):
        hits = self.matcher.scan_chunks([chunk(0, "合并左束支传导阻滞时诊断困难。")])
        self.assertEqual([(h.category, h.code) for h in hits], [("exam_basis", "左束支传导阻滞")])

    def test_exam_basis_has_no_substring_linking(self):
        linked = self.matcher.match_nodes([{"id": "x", "label": "ExamBasis", "name": "弓背"}], "心电图示 ST 段抬高")["x"]
        self.assertFalse(linked.matched)

    def test_short_ascii_standard_names_are_ignored_too(self):
        self.assertEqual(by_name(self.matcher.scan_chunks([chunk(0, "每次 5 Mg，每日两次。")]), "Mg"), [])

    def test_term_split_across_a_line_break(self):
        hits = self.matcher.scan_chunks([
            chunk(0, "血压持续升高诊断为高血\n压。"),
            chunk(1, "替罗\n非班静脉泵入。"),
        ])
        self.assertIn("高血压", re.sub(r"\s+", "", by_name(hits, "高血压")[0].context))   # 标准名跨行：引句仍包住整个词
        self.assertEqual(by_name(hits, "替罗非班")[0].name, "替罗非班")                  # 别名跨行：节点名不带换行

    def test_category_whitelist(self):
        hits = self.matcher.scan_chunks([chunk(0, "高血压患者服用氨氯地平。")], category_whitelist={"drug"})
        self.assertEqual([h.name for h in hits], ["氨氯地平"])

    def test_empty_inputs(self):
        self.assertEqual(self.matcher.scan_chunks([]), [])
        self.assertEqual(self.matcher.scan_chunks([chunk(0, "")]), [])


class DictionaryIdentifyTest(unittest.IsolatedAsyncioTestCase):
    CLASSES = [
        {"classCode": "Disease", "className": "疾病"},
        {"classCode": "Complication", "className": "并发症"},
        {"classCode": "Symptom", "className": "症状"},
        {"classCode": "Drug", "className": "药品"},
        {"classCode": "LabBasis", "className": "检验依据"},
        {"classCode": "ExamBasis", "className": "检查依据"},
        {"classCode": "DosageRegimen", "className": "用药方案"},   # 没有字典的类
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = make_settings(Path(self.tmp.name))
        self.db = Database(settings.sqlite_path)
        self.service = KnowledgeCenterService(self.db, settings)
        seed(self.db)
        invalidate_dict_matcher()

    def tearDown(self):
        invalidate_dict_matcher()
        self.tmp.cleanup()

    def _install_llm(self, judge=None, identify=None, fail_judge=False):
        calls = {"judge": [], "identify": []}

        def default_judge(prompt: str):
            items = []
            for line in prompt.splitlines():
                matched = re.match(r"(\d+)\. (.+?) \|", line)
                if not matched:
                    continue
                index, name = int(matched.group(1)), matched.group(2)
                if name == "头晕":
                    items.append({"index": index, "keep": False})
                elif name == "高血压":
                    items.append({"index": index, "keep": True, "label": "NotAClass"})   # 越界类型 → 回退默认
                else:
                    items.append({"index": index, "keep": True})
            items.append({"index": 999, "keep": True})                                      # 未知序号 → 忽略
            return {"items": items}

        async def fake_chat(prompt, **_kwargs):
            if "候选词条" in prompt:
                calls["judge"].append(prompt)
                if fail_judge:
                    raise RuntimeError("judge unavailable")
                return json.dumps((judge or default_judge)(prompt), ensure_ascii=False)
            calls["identify"].append(prompt)
            payload = (identify or {"items": [{"name": "阿司匹林300mg嚼服", "label": "DosageRegimen",
                                               "evidence": "确诊后立即嚼服阿司匹林300mg", "section": "用药"}]})
            return json.dumps(payload, ensure_ascii=False)

        self.service.llm._chat = fake_chat
        return calls

    def _chunks(self):
        return [
            chunk(0, "高血压是常见慢性病，需长期治疗。", "概述"),
            chunk(1, "高血压患者可选用氨氯地平。头晕少见。", "治疗"),
            chunk(2, "高血压合并 CKD 时注意剂量。", "治疗"),
        ]

    async def _run(self, **kwargs):
        return await self.service._identify_entities_from_dictionary(
            "doc1", "标题", "正文", self.CLASSES, "fake-test-model", self._chunks(), **kwargs
        )

    async def test_judged_entities_carry_default_or_allowed_label(self):
        self._install_llm()
        entities = await self._run()
        got = {(e["label"], e["name"]) for e in entities}
        self.assertIn(("Disease", "高血压"), got)          # 越界类型回退默认类型
        self.assertIn(("Drug", "氨氯地平"), got)
        self.assertIn(("Disease", "CKD"), got)          # 标准名不在文中 → 用文中写法，仍归疾病类
        self.assertIn(("DosageRegimen", "阿司匹林300mg嚼服"), got)   # 无字典类仍由 LLM 识别
        self.assertNotIn(("Symptom", "头晕"), got)          # keep=false 被丢弃
        hp = next(e for e in entities if e["name"] == "高血压")
        self.assertEqual(hp["scan_mentions"], 3)
        self.assertEqual(hp["section"], "概述")
        self.assertTrue(hp["evidence"])

    async def test_scanned_names_link_to_codes(self):
        self._install_llm()
        entities = await self._run()
        matcher = get_dict_matcher(self.db)
        targets = [{"id": f"{e['label']}|{e['name']}", "label": e["label"], "name": e["name"]} for e in entities]
        linked = matcher.match_nodes(targets, "")
        self.assertEqual(linked["Disease|高血压"].term_code, "I10")
        self.assertEqual(linked["Drug|氨氯地平"].term_code, "D1")
        self.assertEqual(linked["Disease|CKD"].term_code, "N18")

    async def test_judge_failure_keeps_frequent_terms_only(self):
        self._install_llm(fail_judge=True)
        entities = await self._run()
        names = {e["name"] for e in entities}
        self.assertIn("高血压", names)       # 出现 3 个片段 → 兜底保留
        self.assertNotIn("头晕", names)      # 只出现 1 次 → 不保留

    async def test_pack_whitelist_restricts_scan(self):
        calls = self._install_llm()
        entities = await self._run(pack_categories=["drug"])
        self.assertNotIn(("Disease", "高血压"), {(e["label"], e["name"]) for e in entities})
        self.assertTrue(all("氨氯地平" in line for line in calls["judge"][0].splitlines() if " | " in line))
        self.assertIn("- 疾病（Disease）", calls["identify"][0])   # 白名单外的类照常交给 LLM 识别，不会静默消失

    async def test_empty_dictionary_falls_back_to_full_llm_identification(self):
        with self.db.connect() as conn:
            conn.execute("DELETE FROM nlp_lexicon_terms")
        invalidate_dict_matcher()
        stub = AsyncMock(return_value=[{"label": "Disease", "name": "高血压"}])
        with patch.object(self.service, "_identify_graph_entities", stub):
            entities = await self._run()
        self.assertEqual(entities, [{"label": "Disease", "name": "高血压"}])
        stub.assert_awaited_once()
        self.assertEqual(stub.await_args.args[1], self.CLASSES)   # 全部类交给 LLM

    async def test_no_unbound_entities_does_not_fail(self):
        """文档里没有无字典类的实体时，字典实体照常返回，不能让整次抽取失败。"""
        self._install_llm(identify={"items": []})
        entities = await self._run()
        self.assertIn(("Disease", "高血压"), {(e["label"], e["name"]) for e in entities})
        self.assertFalse(any(e["label"] == "DosageRegimen" for e in entities))

    async def test_all_dictionary_template_keeps_only_dictionary_candidates_from_llm(self):
        """模板的类全部有字典时，LLM 识别只为收集检验标本/临床术语类字典候选。"""
        self._install_llm(identify={
            "items": [{"name": "假想病", "label": "Disease"}],
            "dictionary_mentions": [{"name": "血清", "category": "lab_sample", "evidence": "留取血清送检"}],
        })
        entities = await self.service._identify_entities_from_dictionary(
            "doc1", "标题", "留取血清送检", self.CLASSES[:1] + self.CLASSES[3:4], "fake-test-model", self._chunks(),
        )
        got = {(e["label"], e["name"]) for e in entities}
        self.assertNotIn(("Disease", "假想病"), got)                    # 模型顺手列的实体不入图
        self.assertIn(("Disease", "高血压"), got)                      # 字典词照常保留
        self.assertTrue(any(e.get("candidate_category") == "lab_sample" for e in entities))

    async def test_unbound_identification_failure_is_not_a_success(self):
        async def failing(_prompt, **_kwargs):
            raise RuntimeError("llm down")

        self.service.llm._chat = failing
        with self.assertRaises(RuntimeError):
            await self._run()

    def test_cache_strategy_follows_dictionary_and_strategy(self):
        payload = {"node_classes": self.CLASSES, "relation_templates": []}
        before = self.service._graph_cache_strategy(payload)
        seed(self.db, [("extra", "X9", "额外词条", [], "disease")])
        after = self.service._graph_cache_strategy(payload)
        self.assertNotEqual(before, after)
        self.service.sys_config.save_configs_batch({"graph_identify_strategy": "llm"})
        self.assertNotEqual(after, self.service._graph_cache_strategy(payload))


class RelationCandidateQuotaTest(unittest.TestCase):
    def test_basis_edges_get_their_own_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            service = KnowledgeCenterService(Database(settings.sqlite_path), settings)
            service.sys_config.save_configs_batch({
                "graph_relation_candidate_max": "20",
                "graph_basis_candidate_quota": "8",
            })
            nodes = [{"label": "Disease", "name": "主病"}]
            nodes += [{"label": label, "name": f"{prefix}{i}"} for prefix, label in
                      (("L", "LabBasis"), ("E", "ExamBasis"), ("S", "Symptom"), ("G", "Drug"), ("T", "Treatment"))
                      for i in range(30)]
            text = "主病 " + " ".join(n["name"] for n in nodes[1:])
            templates = [
                {"relationCode": "DISEASE_HAS_LAB_BASIS", "relationName": "检验依据", "sourceClassCode": "Disease", "targetClassCode": "LabBasis"},
                {"relationCode": "DISEASE_HAS_EXAM_BASIS", "relationName": "检查依据", "sourceClassCode": "Disease", "targetClassCode": "ExamBasis"},
                {"relationCode": "HAS_SYMPTOM", "relationName": "症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
                {"relationCode": "HAS_DRUG", "relationName": "药品", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                {"relationCode": "RECOMMEND_TREATMENT", "relationName": "治疗", "sourceClassCode": "Disease", "targetClassCode": "Treatment"},
            ]
            candidates = service._generate_relation_candidates(nodes, templates, [chunk(0, text)])
            by_type: dict[str, int] = {}
            for cand in candidates:
                by_type[cand["type"]] = by_type.get(cand["type"], 0) + 1
            self.assertEqual(by_type.get("DISEASE_HAS_LAB_BASIS"), 8)
            self.assertEqual(by_type.get("DISEASE_HAS_EXAM_BASIS"), 8)
            others = sum(count for code, count in by_type.items() if "BASIS" not in code)
            self.assertLessEqual(others, 20)
            self.assertTrue(all(by_type.get(code, 0) >= 1 for code in ("HAS_SYMPTOM", "HAS_DRUG", "RECOMMEND_TREATMENT")))


class CandidateCollectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_candidate_collection_runs_after_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            service = KnowledgeCenterService(Database(settings.sqlite_path), settings)
            parsed = {"nodes": [], "relationships": []}

            async def fake_extract(*_args, **_kwargs):
                return parsed

            collected = []

            def fake_collect(db, doc_id, **kwargs):
                collected.append(doc_id)
                return 0

            with patch.object(service, "_persist_graph", lambda *a, **k: ([], [])), \
                 patch.object(service, "_llm_extract_graph", fake_extract), \
                 patch("app.services.dict_candidates.collect_document", fake_collect):
                await service._extract_graph_with_llm(
                    "doc1", "标题", "正文", {"node_classes": [], "relation_templates": []}, "tpl", "hash", "model"
                )
            self.assertEqual(collected, ["doc1"])


if __name__ == "__main__":
    unittest.main()
