"""治疗方案（TREATMENT_PALN）按章节构建 —— 回归测试。

覆盖：
1. 章节标题的编号层级与名称清洗（split_heading）。
2. 从切片章节序列推导治疗方案及其覆盖的切片（extract_plan_sections）：
   中式编号文档、小数编号文档、同级方案互相替换、编号重新从头开始、排除非方案标题。
3. 方案成员关系与"疾病→方案"关系的确定性构建（build_plan_relations）：
   章节内成员、章节外成员不连、否定句不连、主疾病选择、方案节点缺失时不连。
4. 字典先行的识别把"治疗类章节标题"建成方案实体：与治疗字典词同名时归方案而不是治疗项目，
   没有字典词的方案也会建出来，方案类不再交给 LLM 自由识别。
5. 抽取结果合并后的清理：LLM 自己造的方案节点被丢弃，与方案同名的其它类节点被折叠。
6. 提示词里的治疗方案定义。
"""

from __future__ import annotations

import json
import tempfile
import unittest

from pathlib import Path

from app.db.database import Database
from app.services.dict_matcher import DictHit, invalidate_dict_matcher
from app.services.knowledge_center.graph_plans import (
    DISEASE_HAS_PLAN,
    PLAN_CLASS,
    Numbering,
    PlanSection,
    build_plan_relations,
    extract_plan_sections,
    split_heading,
)
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.prompt_service import PromptService
import test_dictionary_first_identify as base


def chunk(index, content, section=""):
    return {"content": content, "section_title": section, "page_no": 1, "chunk_index": index}


def outline(items, start=0):
    """items: [(section_title, chunk_count)] → chunk list in document order."""
    chunks, index = [], start
    for title, count in items:
        for _ in range(count):
            chunks.append(chunk(index, f"{title} 正文{index}。", title))
            index += 1
    return chunks


STEMI_OUTLINE = [
    ("急性ST段抬高型心肌梗死诊断和治疗指南（2019）", 1),
    ("一、初始诊断", 2),
    ("3．心电图：", 2),
    ("二、院前及院内急救", 1),
    ("再灌注治疗", 1),
    ("一、再灌注策略选择", 1),
    ("二、PCI", 1),
    ("（一）直接PCI适应证", 1),
    ("（四）直接PCI的抗栓治疗", 2),
    ("1．围术期抗血小板治疗", 1),
    ("2．围术期抗凝治疗：", 2),
    ("3．接受口服抗凝药治疗患者的围术期抗栓治疗：", 1),
    ("三、溶栓治疗", 1),
    ("（一）溶栓指征", 1),
    ("（三）溶栓药物", 2),
    ("（六）溶栓患者的抗栓治疗", 1),
    ("1．抗血小板治疗：", 1),
    ("（七）出血并发症及其处理", 1),
    ("四、CABG", 1),
    ("一、生命体征监护", 1),
    ("二、低温治疗", 1),
    ("三、药物治疗", 2),
]
CONSENSUS_OUTLINE = [
    ("急性 ST 段抬高型心肌梗死溶栓治疗专家共识", 2),
    ("1 STEMI 早期快速诊断", 2),
    ("3 STEMI 早期再灌注策略选择", 1),
    ("3.1 基本原则", 1),
    ("4 溶栓治疗", 1),
    ("4.1 开展院前溶栓治疗的基本条件", 1),
    ("4.2 院前溶栓治疗的适应证和禁忌证", 1),
    ("4.4 抗血小板、抗凝治疗", 2),
    ("（1）抗血小板治疗", 1),
    ("4.5 溶栓药物和溶栓方案", 1),
    ("4.7 溶栓后 PCI 策略", 1),
    ("5 溶栓治疗并发症的识别与处理", 1),
    ("6 STEMI 救治体系建设与院前溶栓治疗", 1),
]


def plan_of(plans, chunks, index):
    """切片 index 归属的方案名（无方案返回 None）。"""
    title = chunks[index]["section_title"]
    return next((p.name for p in plans if index in p.chunks), None) if title else None


def by_title(plans, chunks, title):
    index = next(i for i, c in enumerate(chunks) if c["section_title"] == title)
    return plan_of(plans, chunks, index)


CN = Numbering(single_rank=3.0, cn_item_rank=1.0)                            # 中式编号，没有"第X章"
DEC = Numbering(single_rank=1.0, cn_item_rank=2.0, max_depth=2.0, primary_style="num")   # 小数编号


class SplitHeadingTest(unittest.TestCase):
    def test_chinese_numbered_document(self):
        cases = {
            "三、溶栓治疗": (1, "溶栓治疗"),
            "（六）溶栓患者的抗栓治疗": (2, "溶栓患者的抗栓治疗"),
            "2．围术期抗凝治疗：": (3, "围术期抗凝治疗"),
            "4．常用降压药": (3, "常用降压药"),
            "4 溶栓治疗": (3, "溶栓治疗"),              # 中式文档里"N xxx"也是第三层
            "（1）适应证": (3.5, "适应证"),
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(split_heading(title, CN), expected)

    def test_decimal_numbered_document(self):
        cases = {
            "4 溶栓治疗": (1, "溶栓治疗"),
            "4. 溶栓治疗": (1, "溶栓治疗"),
            "4．常用降压药": (1, "常用降压药"),
            "4.4 抗血小板、抗凝治疗": (2, "抗血小板、抗凝治疗"),
            "4.4.1 院前溶栓": (3, "院前溶栓"),
            "（1）适应证": (2.5, "适应证"),             # 比最深的小数编号再低半级
            "一、禁忌证": (2, "禁忌证"),                # 零星的"一、"只是小节，不会关掉上级方案
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(split_heading(title, DEC), expected)

    def test_chapters_push_chinese_numerals_down(self):
        numbered = Numbering.for_document(["第一章 总论", "第二节 诊断标准", "一、抗凝治疗", "二、康复治疗"])
        self.assertEqual(
            (numbered.chapter_rank, numbered.section_rank, numbered.cn_item_rank, numbered.single_rank),
            (1.0, 2.0, 3.0, 5.0),
        )
        self.assertEqual(split_heading("第二节 溶栓", numbered), (2, "溶栓"))
        self.assertEqual(split_heading("一、抗凝治疗", numbered), (3, "抗凝治疗"))
        self.assertEqual(split_heading("1．围术期处理", numbered), (5, "围术期处理"))

    def test_document_style_detection(self):
        chinese = Numbering.for_document(["一、初始诊断", "二、急救", "3．心电图"])
        self.assertEqual((chinese.single_rank, chinese.cn_item_rank, chinese.primary_style), (3.0, 1.0, "cn"))
        decimal = Numbering.for_document(["1 概述", "4 溶栓治疗", "4.4 抗凝治疗", "一、禁忌证"])
        self.assertEqual(
            (decimal.single_rank, decimal.cn_item_rank, decimal.primary_style, decimal.arabic_paren_rank),
            (1.0, 2.0, "num", 2.5),
        )

    def test_unnumbered(self):
        self.assertEqual(split_heading("再灌注治疗", CN), (None, "再灌注治疗"))
        self.assertEqual(split_heading("急性ST段抬高型心肌梗死诊断和治疗指南（2019）", CN),
                         (None, "急性ST段抬高型心肌梗死诊断和治疗指南(2019)"))   # 全角括号按 NFKC 归一

    def test_glued_numbering_and_part_dividers(self):
        self.assertEqual(split_heading("5高血压的治疗", DEC), (1, "高血压的治疗"))   # 编号与标题粘连
        self.assertEqual(split_heading("第一部分:溶栓治疗", CN), (None, "溶栓治疗"))
        self.assertEqual(split_heading("12导联心电图", CN), (None, "12导联心电图"))   # 量词式的数字不是编号
        self.assertEqual(split_heading("3级预防", CN), (None, "3级预防"))
        self.assertEqual(split_heading("2型糖尿病患者的降压治疗", CN), (None, "2型糖尿病患者的降压治疗"))


class ExtractPlanSectionsTest(unittest.TestCase):
    def test_chinese_numbered_document(self):
        chunks = outline(STEMI_OUTLINE)
        levels = [("再灌注治疗", 1), ("急性st段抬高型心肌梗死诊断和治疗指南（2019）", 1)]
        plans = extract_plan_sections(chunks, heading_levels=levels)
        self.assertEqual(
            [p.name for p in plans],
            ["再灌注治疗", "直接PCI的抗栓治疗", "围术期抗血小板治疗", "围术期抗凝治疗",
             "溶栓治疗", "溶栓患者的抗栓治疗", "抗血小板治疗", "低温治疗", "药物治疗"],
        )
        expect = {
            "二、PCI": "再灌注治疗",                       # 无编号的上级章节 → 其下各节都归它
            "（一）直接PCI适应证": "再灌注治疗",
            "（四）直接PCI的抗栓治疗": "直接PCI的抗栓治疗",
            "2．围术期抗凝治疗：": "围术期抗凝治疗",
            "3．接受口服抗凝药治疗患者的围术期抗栓治疗：": "直接PCI的抗栓治疗",   # 非方案的小节归上级方案
            "（三）溶栓药物": "溶栓治疗",
            "1．抗血小板治疗：": "抗血小板治疗",
            "（七）出血并发症及其处理": "溶栓治疗",
            "四、CABG": "再灌注治疗",
            "一、初始诊断": None,
            "3．心电图：": None,
            "一、生命体征监护": None,                     # 一级编号从头再来 = 新章节，不再归上一个方案
        }
        for title, plan in expect.items():
            with self.subTest(title=title):
                self.assertEqual(by_title(plans, chunks, title), plan)

    def test_decimal_numbered_document(self):
        chunks = outline(CONSENSUS_OUTLINE)
        plans = extract_plan_sections(chunks)       # 没有解析层级：无编号标题按最上层处理
        self.assertEqual([p.name for p in plans], ["溶栓治疗", "抗血小板、抗凝治疗", "抗血小板治疗", "溶栓药物和溶栓方案", "溶栓后 PCI 策略"])
        expect = {
            "4.1 开展院前溶栓治疗的基本条件": "溶栓治疗",
            "4.2 院前溶栓治疗的适应证和禁忌证": "溶栓治疗",
            "（1）抗血小板治疗": "抗血小板治疗",           # 更深的条目标题自己就是方案（比小节深一层）
            "3 STEMI 早期再灌注策略选择": None,        # "选择"不是方案
            "5 溶栓治疗并发症的识别与处理": None,     # "识别"不是方案
            "6 STEMI 救治体系建设与院前溶栓治疗": None,
        }
        for title, plan in expect.items():
            with self.subTest(title=title):
                self.assertEqual(by_title(plans, chunks, title), plan)

    def test_first_heading_is_the_document_title(self):
        chunks = outline([("急性心肌梗死治疗指南", 1), ("一、抗凝治疗", 1)])
        plans = extract_plan_sections(chunks)
        self.assertEqual([p.name for p in plans], ["抗凝治疗"])
        self.assertEqual(plans[0].chunks, [1])

    def test_empty_or_headingless_chunks(self):
        self.assertEqual(extract_plan_sections([]), [])
        self.assertEqual(extract_plan_sections([chunk(0, "只有正文，没有标题。", "")]), [])

    def test_population_headings_are_not_plans(self):
        chunks = outline([
            ("急性ST段抬高型心肌梗死指南", 1),
            ("再灌注治疗", 1),
            ("（一）未行急诊再灌注治疗患者", 1),
            ("（四）接受口服抗凝药治疗的患者", 1),
            ("5.1.1降压治疗的获益人群", 1),
            ("5.1.2启动降压药物治疗的时机", 1),
        ])
        plans = extract_plan_sections(chunks)
        self.assertEqual([p.name for p in plans], ["再灌注治疗"])
        self.assertEqual(by_title(plans, chunks, "5.1.1降压治疗的获益人群"), None)   # 不归上一个方案

    def test_sibling_branch_is_not_absorbed_by_the_previous_plan(self):
        chunks = outline([
            ("中国高血压防治指南", 1),
            ("5高血压的治疗", 1),
            ("5.2.2高血压的药物治疗", 1),
            ("5.2.3高血压的器械治疗", 1),
            ("5.2.4.1中医对高血压的认识", 2),
            ("5.2.4.2中医体质辨识与调理", 1),
        ])
        plans = extract_plan_sections(chunks)
        self.assertEqual([p.name for p in plans], ["高血压的治疗", "高血压的药物治疗", "高血压的器械治疗"])
        self.assertEqual(by_title(plans, chunks, "5.2.3高血压的器械治疗"), "高血压的器械治疗")
        # 5.2.4.x 是另一个小节的内容，不能因为"5.2.3"是前面最近的方案就归它
        self.assertEqual(by_title(plans, chunks, "5.2.4.1中医对高血压的认识"), "高血压的治疗")
        self.assertEqual(by_title(plans, chunks, "5.2.4.2中医体质辨识与调理"), "高血压的治疗")

    def test_plain_subsections_in_a_chinese_document(self):
        chunks = outline([
            ("急性心肌梗死治疗指南", 1),
            ("一、抗凝治疗", 1), ("1 适应证", 1), ("2 监测", 1),
            ("二、康复治疗", 1),
        ])
        plans = extract_plan_sections(chunks)
        self.assertEqual([p.name for p in plans], ["抗凝治疗", "康复治疗"])
        self.assertEqual(by_title(plans, chunks, "1 适应证"), "抗凝治疗")     # "N xxx"在中式文档里是第三层
        self.assertEqual(by_title(plans, chunks, "2 监测"), "抗凝治疗")

    def test_stray_chinese_item_does_not_close_a_plan_in_a_decimal_document(self):
        chunks = outline([
            ("急性ST段抬高型心肌梗死溶栓治疗专家共识", 1),
            ("4 溶栓治疗", 1), ("一、禁忌证", 1), ("4.4 抗血小板、抗凝治疗", 1),
        ])
        plans = extract_plan_sections(chunks)
        self.assertEqual([p.name for p in plans], ["溶栓治疗", "抗血小板、抗凝治疗"])
        self.assertIsNone(by_title(plans, chunks, "一、禁忌证"))      # 禁忌小节里提到的词不算方案成员

    def test_sections_under_the_second_chapter_are_not_taken_by_the_first(self):
        chunks = outline([
            ("冠心病治疗手册", 1),
            ("第一章 缺血性心脏病药物治疗", 1), ("一、抗血小板治疗", 1), ("第二节 介入治疗", 1), ("一、抗凝治疗", 1),
        ])
        plans = extract_plan_sections(chunks, doc_title="冠心病治疗手册")
        self.assertEqual([p.name for p in plans], ["缺血性心脏病药物治疗", "抗血小板治疗", "介入治疗", "抗凝治疗"])
        self.assertEqual(plans[3].chunks, [4])     # 第二节下的"一、抗凝治疗"不归第一节里的方案

    def test_contraindication_sections_are_outside_member_scope(self):
        chunks = outline([
            ("急性ST段抬高型心肌梗死指南", 1),
            ("二、再灌注策略选择", 1), ("三、溶栓治疗", 1), ("（一）溶栓指征", 1), ("（二）禁忌证", 1),
        ])
        plans = extract_plan_sections(chunks)
        self.assertEqual(by_title(plans, chunks, "（一）溶栓指征"), "溶栓治疗")
        self.assertIsNone(by_title(plans, chunks, "（二）禁忌证"))   # 禁忌证里提到的药不算溶栓治疗的成员


def hit(category, name, chunk_indexes, surfaces=None, **extra):
    return DictHit(
        category=category, name=name, standard_term=name, codes=("X",), surfaces=surfaces or {name: len(chunk_indexes)},
        mentions=len(chunk_indexes), first_chunk=min(chunk_indexes), chunk_indexes=tuple(chunk_indexes),
        context="", section="", **extra,
    )


PLAN_TEMPLATES = [
    {"relationCode": "TREATMENT_PALN_HAS_DRUG", "sourceClassCode": PLAN_CLASS, "targetClassCode": "Drug"},
    {"relationCode": "TREATMENT_PALN_HAS_OPERATION", "sourceClassCode": PLAN_CLASS, "targetClassCode": "Operation"},
    {"relationCode": "TREATMENT_PALN_HAS_TREATMENT", "sourceClassCode": PLAN_CLASS, "targetClassCode": "Treatment"},
    {"relationCode": DISEASE_HAS_PLAN, "sourceClassCode": "Disease", "targetClassCode": PLAN_CLASS},
    {"relationCode": "RECOMMEND_TREATMENT", "sourceClassCode": "Disease", "targetClassCode": "Treatment"},
]
PLAN_NODES = [
    {"label": PLAN_CLASS, "name": "抗血小板、抗凝治疗"},
    {"label": "Drug", "name": "阿司匹林"},
    {"label": "Drug", "name": "替罗非班"},
    {"label": "Operation", "name": "经皮冠状动脉介入治疗"},
    {"label": "Treatment", "name": "抗栓治疗"},
    {"label": "Disease", "name": "急性ST段抬高型心肌梗死"},
    {"label": "Disease", "name": "糖尿病"},
    {"label": "Symptom", "name": "胸痛"},
]


class BuildPlanRelationsTest(unittest.TestCase):
    def setUp(self):
        self.chunks = [
            chunk(0, "STEMI 患者可使用替罗非班。", "概述"),
            chunk(1, "急性ST段抬高型心肌梗死需抗栓治疗。", "4 溶栓治疗"),
            chunk(2, "急性ST段抬高型心肌梗死确诊后立即嚼服阿司匹林。", "4.4 抗血小板、抗凝治疗"),
            chunk(3, "不推荐溶栓治疗合并磺达肝癸钠抗凝。必要时行经皮冠状动脉介入治疗。合并糖尿病患者注意血糖。", "4.4 抗血小板、抗凝治疗"),
        ]
        self.plan = PlanSection(name="抗血小板、抗凝治疗", title="4.4 抗血小板、抗凝治疗", rank=2, first_chunk=2, chunks=[2, 3])
        self.hits = [
            hit("drug", "阿司匹林", [2]),
            hit("drug", "磺达肝癸钠", [3]),
            hit("drug", "替罗非班", [0]),                      # 只出现在方案之外
            hit("procedure", "经皮冠状动脉介入治疗", [0, 3]),
            hit("treatment", "抗栓治疗", [1]),                  # 只出现在方案之外
            hit("disease", "急性ST段抬高型心肌梗死", [1, 2]),
            hit("disease", "糖尿病", [3]),                     # 方案里顺带提到的合并症
            hit("symptom", "胸痛", [2]),                        # 模板里没有方案→症状的关系
        ]
        node = {"label": "Drug", "name": "磺达肝癸钠"}
        self.nodes = [*PLAN_NODES, node]

    def _build(self, **overrides):
        kwargs = {"plans": [self.plan], "hits": self.hits, "nodes": self.nodes,
                  "relation_templates": PLAN_TEMPLATES, "chunks": self.chunks, **overrides}
        return build_plan_relations(**kwargs)

    def test_members_found_in_the_plan_chapter(self):
        triples = {(r["start"], r["type"], r["end"]) for r in self._build()}
        self.assertIn(("抗血小板、抗凝治疗", "TREATMENT_PALN_HAS_DRUG", "阿司匹林"), triples)
        self.assertIn(("抗血小板、抗凝治疗", "TREATMENT_PALN_HAS_OPERATION", "经皮冠状动脉介入治疗"), triples)
        self.assertNotIn(("抗血小板、抗凝治疗", "TREATMENT_PALN_HAS_DRUG", "替罗非班"), triples)      # 章节外
        self.assertNotIn(("抗血小板、抗凝治疗", "TREATMENT_PALN_HAS_TREATMENT", "抗栓治疗"), triples)  # 章节外
        self.assertNotIn(("抗血小板、抗凝治疗", "TREATMENT_PALN_HAS_DRUG", "磺达肝癸钠"), triples)    # 否定句
        self.assertIn(("急性ST段抬高型心肌梗死", DISEASE_HAS_PLAN, "抗血小板、抗凝治疗"), triples)
        self.assertNotIn(("糖尿病", DISEASE_HAS_PLAN, "抗血小板、抗凝治疗"), triples)   # 顺带提到的疾病不挂方案

    def test_evidence_is_the_sentence_inside_the_chapter(self):
        aspirin = next(r for r in self._build() if r["end"] == "阿司匹林")
        self.assertIn("嚼服阿司匹林", aspirin["evidence"])
        self.assertEqual(aspirin["evidence"], "急性ST段抬高型心肌梗死确诊后立即嚼服阿司匹林。")
        disease = next(r for r in self._build() if r["type"] == DISEASE_HAS_PLAN)
        self.assertIn("急性ST段抬高型心肌梗死", disease["evidence"])

    def test_plan_without_a_node_is_skipped(self):
        nodes = [n for n in self.nodes if n["name"] != "抗血小板、抗凝治疗"]
        self.assertEqual(self._build(nodes=nodes), [])

    def test_main_disease_falls_back_to_the_document_topic(self):
        hits = [h for h in self.hits if h.category != "disease"] + [hit("disease", "急性心肌梗死", [0])]
        relations = self._build(hits=hits, nodes=[*self.nodes, {"label": "Disease", "name": "急性心肌梗死"}])
        self.assertIn(("急性心肌梗死", DISEASE_HAS_PLAN, "抗血小板、抗凝治疗"), {(r["start"], r["type"], r["end"]) for r in relations})

    def test_relation_type_absent_from_the_template_is_not_used(self):
        relations = self._build(relation_templates=PLAN_TEMPLATES[:1])
        self.assertEqual({r["type"] for r in relations}, {"TREATMENT_PALN_HAS_DRUG"})

    def test_negation_is_judged_per_clause(self):
        chunks = [chunk(0, "对阿司匹林不能耐受者，可改用氯吡格雷。", "三、抗栓治疗")]
        plans = extract_plan_sections(chunks)
        nodes = [
            {"label": PLAN_CLASS, "name": "抗栓治疗"}, {"label": "Drug", "name": "阿司匹林"}, {"label": "Drug", "name": "氯吡格雷"},
        ]
        hits = [hit("drug", "阿司匹林", [0]), hit("drug", "氯吡格雷", [0])]
        triples = {(r["start"], r["type"], r["end"]) for r in build_plan_relations(plans, hits, nodes, PLAN_TEMPLATES, chunks)}
        self.assertNotIn(("抗栓治疗", "TREATMENT_PALN_HAS_DRUG", "阿司匹林"), triples)   # 被否定的是阿司匹林
        self.assertIn(("抗栓治疗", "TREATMENT_PALN_HAS_DRUG", "氯吡格雷"), triples)      # 同句的氯吡格雷不受牵连

    def test_disease_without_a_node_falls_back_to_one_with_a_node(self):
        hits = [h for h in self.hits if h.category != "disease"] + [
            hit("disease", "肾功能不全", [2, 3]),            # 章节里出现最多，但没有进图
            hit("disease", "急性心肌梗死", [0]),
        ]
        relations = self._build(hits=hits, nodes=[*self.nodes, {"label": "Disease", "name": "急性心肌梗死"}])
        self.assertIn(
            ("急性心肌梗死", DISEASE_HAS_PLAN, "抗血小板、抗凝治疗"), {(r["start"], r["type"], r["end"]) for r in relations},
        )
        self.assertFalse(any(r["type"] == DISEASE_HAS_PLAN for r in self._build(hits=hits)))   # 没有已入图的疾病：宁可不连


class PlanIdentificationTest(unittest.IsolatedAsyncioTestCase):
    CLASSES = [
        {"classCode": "Disease", "className": "疾病"},
        {"classCode": "Drug", "className": "药品"},
        {"classCode": "Treatment", "className": "治疗项目"},
        {"classCode": PLAN_CLASS, "className": "治疗方案"},
        {"classCode": "DosageRegimen", "className": "用药方案"},
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = base.make_settings(Path(self.tmp.name))
        self.db = Database(settings.sqlite_path)
        self.service = KnowledgeCenterService(self.db, settings)
        base.seed(self.db)
        invalidate_dict_matcher()

    def tearDown(self):
        invalidate_dict_matcher()
        self.tmp.cleanup()

    async def test_chapter_headings_become_plan_entities(self):
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES ('t1', 'ZL1', '降压药物治疗', '[]', 'treatment', 'now', 'now')",
            )
        invalidate_dict_matcher()
        chunks = [
            base.chunk(0, "高血压是常见慢性病，需长期治疗。", "概述"),
            base.chunk(1, "降压药物治疗首选长效制剂，氨氯地平每日一次。", "一、降压药物治疗"),
            base.chunk(2, "定期随访，监测血压。", "二、随访管理"),
        ]
        calls = {"identify": [], "judge": []}

        async def fake_chat(prompt, **_kwargs):
            if "候选词条" in prompt:
                calls["judge"].append(prompt)
                return json.dumps({"items": [{"index": 1, "keep": True}, {"index": 2, "keep": True}]}, ensure_ascii=False)
            calls["identify"].append(prompt)
            return json.dumps({"items": []}, ensure_ascii=False)

        self.service.llm._chat = fake_chat
        context = {}
        entities = await self.service._identify_entities_from_dictionary(
            "doc1", "标题", "正文", self.CLASSES, "fake-test-model", chunks, plan_context=context,
        )
        got = {(e["label"], e["name"]) for e in entities}
        self.assertIn((PLAN_CLASS, "降压药物治疗"), got)      # 与治疗字典词同名 → 归治疗方案
        self.assertIn((PLAN_CLASS, "随访管理"), got)          # 没有字典词的方案也建出来
        self.assertNotIn(("Treatment", "降压药物治疗"), got)
        self.assertIn(("Disease", "高血压"), got)
        self.assertIn(("Drug", "氨氯地平"), got)
        # 方案不进 LLM 相关性判断，也不再交给 LLM 自由识别
        self.assertTrue(all("降压药物治疗" not in line.split(" | ")[0] for line in calls["judge"][0].splitlines() if " | " in line))
        self.assertNotIn("治疗方案（TREATMENT_PALN）", calls["identify"][0])
        self.assertIn("用药方案（DosageRegimen）", calls["identify"][0])
        self.assertEqual([p.name for p in context["plans"]], ["降压药物治疗", "随访管理"])
        self.assertIn("氨氯地平", {h.name for h in context["hits"]})

    async def test_templates_without_plan_class_are_unchanged(self):
        chunks = [base.chunk(0, "高血压是常见慢性病。", "一、降压药物治疗")]
        async def fake_chat(prompt, **_kwargs):
            if "候选词条" in prompt:                      # 字典词条一律保留；无字典类的识别返回空
                return json.dumps({"items": [{"index": 1, "keep": True}, {"index": 2, "keep": True}]}, ensure_ascii=False)
            return json.dumps({"items": []}, ensure_ascii=False)

        self.service.llm._chat = fake_chat
        context = {}
        entities = await self.service._identify_entities_from_dictionary(
            "doc1", "标题", "正文", base.DictionaryIdentifyTest.CLASSES, "fake-test-model", chunks, plan_context=context,
        )
        self.assertFalse(any(e["label"] == PLAN_CLASS for e in entities))

    async def test_shared_alias_does_not_turn_another_term_into_a_plan(self):
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES ('t2', 'ZL2', '替代溶栓治疗', '[\"降压药物治疗\"]', 'treatment', 'now', 'now')",
            )
        invalidate_dict_matcher()
        chunks = [
            base.chunk(0, "降压药物治疗首选长效制剂。替代溶栓治疗也适用，替代溶栓治疗需监测。", "一、降压药物治疗"),
        ]

        async def fake_chat(prompt, **_kwargs):
            if "候选词条" in prompt:
                return json.dumps({"items": [{"index": 1, "keep": True}, {"index": 2, "keep": True}]}, ensure_ascii=False)
            return json.dumps({"items": []}, ensure_ascii=False)

        self.service.llm._chat = fake_chat
        entities = await self.service._identify_entities_from_dictionary(
            "doc1", "标题", "正文", self.CLASSES, "fake-test-model", chunks, plan_context={},
        )
        got = {(e["label"], e["name"]) for e in entities}
        self.assertIn((PLAN_CLASS, "降压药物治疗"), got)        # 方案照常由章节标题建出
        self.assertIn(("Treatment", "替代溶栓治疗"), got)       # 只是因为共用别名，不被整个转成方案


class ApplyPlanStructureTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = base.make_settings(Path(self.tmp.name))
        self.service = KnowledgeCenterService(Database(settings.sqlite_path), settings)

    def tearDown(self):
        self.tmp.cleanup()

    def test_llm_invented_plans_are_dropped_and_structural_relations_added(self):
        chunks = [chunk(0, "急性心肌梗死确诊后立即嚼服阿司匹林。", "三、溶栓治疗")]
        plans = extract_plan_sections(chunks)
        plan = plans[0]
        hits = [hit("drug", "阿司匹林", [0]), hit("disease", "急性心肌梗死", [0])]
        merged = {
            "nodes": [
                {"label": PLAN_CLASS, "name": plan.name, "properties": {}},
                {"label": PLAN_CLASS, "name": "PTCA", "properties": {}},          # LLM 自己造的方案（其实是手术）
                {"label": "Treatment", "name": plan.name, "properties": {"x": "1"}},   # 与方案同名的治疗项目
                {"label": "Drug", "name": "阿司匹林", "properties": {}},
                {"label": "Disease", "name": "急性心肌梗死", "properties": {}},
            ],
            "relationships": [
                {"start": "PTCA", "type": "TREATMENT_PALN_HAS_DRUG", "end": "阿司匹林", "evidence": "x"},
                {"start": "急性心肌梗死", "type": "RECOMMEND_TREATMENT", "end": plan.name, "evidence": "x"},
                {"start": plan.name, "type": "TREATMENT_PALN_HAS_DRUG", "end": "阿司匹林", "evidence": "已有引句"},
            ],
        }
        stats = self.service._apply_plan_structure(merged, chunks, plans, hits, PLAN_TEMPLATES)
        names = {(n["label"], n["name"]) for n in merged["nodes"]}
        self.assertNotIn((PLAN_CLASS, "PTCA"), names)
        self.assertNotIn(("Treatment", plan.name), names)
        self.assertIn((PLAN_CLASS, plan.name), names)
        types = sorted((r["start"], r["type"], r["end"]) for r in merged["relationships"])
        self.assertEqual(types, sorted([
            (plan.name, "TREATMENT_PALN_HAS_DRUG", "阿司匹林"),     # 已有的保留，不重复追加
            ("急性心肌梗死", DISEASE_HAS_PLAN, plan.name),
        ]))
        self.assertEqual(stats, {"dropped_nodes": 2, "dropped_relations": 2, "added_relations": 1})

    def test_focus_scoping_keeps_chapter_based_plan_relations(self):
        chunks = [
            chunk(0, "急性心肌梗死患者应行再灌注治疗：急性心肌梗死确诊后立即溶栓。", "三、溶栓治疗"),
            chunk(1, "溶栓首选阿替普酶，15 mg 静推。", "（三）溶栓药物"),
        ]
        plans = extract_plan_sections(chunks)
        merged = {
            "nodes": [
                {"label": PLAN_CLASS, "name": "溶栓治疗", "properties": {}},
                {"label": "Disease", "name": "急性心肌梗死", "properties": {}},
                {"label": "Drug", "name": "阿替普酶", "properties": {}},
            ],
            "relationships": [],
        }
        self.service._apply_plan_structure(
            merged, chunks, plans, [hit("drug", "阿替普酶", [1]), hit("disease", "急性心肌梗死", [0])], PLAN_TEMPLATES,
        )
        # 聚焦病种时按原文定位引句：这些引句取自归一化后的原文（全角标点已折成半角）
        scoped = self.service._scope_focused_graph(merged, chunks, {"names": {"急性心肌梗死"}, "codes": set()})
        self.assertEqual({(r["start"], r["type"], r["end"]) for r in scoped["relationships"]}, {
            ("急性心肌梗死", DISEASE_HAS_PLAN, "溶栓治疗"),
            ("溶栓治疗", "TREATMENT_PALN_HAS_DRUG", "阿替普酶"),
        })
        self.assertEqual({n["name"] for n in scoped["nodes"]}, {"溶栓治疗", "急性心肌梗死", "阿替普酶"})


class PlanPromptTest(unittest.TestCase):
    def test_plan_class_has_a_definition(self):
        text = PromptService._build_entity_type_descriptions([{"classCode": PLAN_CLASS, "className": "治疗方案"}])
        self.assertIn("章节标题", text)
        self.assertIn("手术项目", text)

    def test_type_rule_treats_chapter_names_as_plans(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules = PromptService(Database(Path(tmp) / "prompt.db"))._graph_type_rules([
                {"classCode": PLAN_CLASS, "className": "治疗方案"},
                {"classCode": "Treatment", "className": "治疗项目"},
            ])
        self.assertIn("章节标题", rules)


if __name__ == "__main__":
    unittest.main()
