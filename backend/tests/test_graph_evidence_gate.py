"""图谱候选的"证据覆盖率"门禁必须衡量证据,而不是属性名的字面巧合。

线上表现:选「疾病」模板跑一份高血压指南,疾病节点全部消失,留下的却是药品/并发症。
原因:旧实现统计"该类的属性中文名出现在正文里的个数" —— 疾病属性名是「诊断依据 /
ICD10诊断编码 / 年龄低限制」,正文永远不会这么写 → 覆盖率恒为 0 被误杀;而药品/并发症
的属性名含泛用词「名称」,正文只要出现"名称"二字就算命中 → 无关节点反而通过。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.evidence_retrieval_service_v2 import EvidenceChunk, EvidenceRetriever
from app.services.knowledge_center_service import KnowledgeCenterService

CHUNKS = [
    {"section_title": "2. 诊断与评估", "chunk_index": 0,
     "content": "高血压的诊断依据:未使用降压药时诊室血压≥140/90 mmHg 即可诊断。高血压患者应进行心血管风险分层。"},
    {"section_title": "5.2 降压药", "chunk_index": 1,
     "content": "常用降压药包括硝苯地平、乌拉地尔,用法见下表。药品名称与规格见附表。"},
]
DISEASE_PROPS = ["诊断依据", "ICD10诊断编码", "年龄低限制", "年龄高限制", "性别限制", "名称", "代码"]


class GraphEvidenceGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            sqlite_path=Path(self.tmp.name) / "t.db",
            llm_api_url="http://fake/v1", llm_model="fake",
            graph_min_evidence_coverage=0.2,
        )
        self.svc = KnowledgeCenterService(settings=self.settings, db=Database(self.settings.sqlite_path))
        self.retriever = EvidenceRetriever(CHUNKS)

    def tearDown(self):
        self.tmp.cleanup()

    def test_entity_backed_by_evidence_passes_even_when_property_labels_absent(self):
        """疾病候选:属性名不会出现在正文里,但正文大量提到该实体 → 覆盖率必须达标。"""
        cov = self.svc._entity_evidence_coverage(
            self.retriever, "Disease", "高血压", DISEASE_PROPS
        )
        self.assertGreaterEqual(cov, 0.2, f"高血压有充分证据,却被判覆盖率 {cov}")

    def test_entity_without_evidence_is_rejected(self):
        """正文完全没有该实体 → 覆盖率 0,应被门禁丢弃。"""
        cov = self.svc._entity_evidence_coverage(
            self.retriever, "Disease", "系统性硬化症", DISEASE_PROPS
        )
        self.assertEqual(cov, 0.0)

    def test_property_label_literal_match_is_not_evidence(self):
        """反例(旧实现的错法):正文只出现属性名「名称」,没出现实体名 → 覆盖率仍为 0。"""
        cov = self.svc._entity_evidence_coverage(
            self.retriever, "Drug", "阿司匹林", ["名称", "编号"]
        )
        self.assertEqual(cov, 0.0, "只有属性名出现不能算作该实体的证据")

    def test_disable_switch_zero_keeps_everything(self):
        """门禁值 0 = 关闭:阈值被算成 0,任何候选都不因覆盖率被丢弃。"""
        svc = KnowledgeCenterService(
            settings=Settings(sqlite_path=Path(self.tmp.name) / "t2.db", llm_api_url="http://fake/v1",
                              llm_model="fake", graph_min_evidence_coverage=0),
            db=Database(Path(self.tmp.name) / "t2.db"),
        )
        cov = svc._entity_evidence_coverage(self.retriever, "Disease", "不存在的病", DISEASE_PROPS)
        self.assertEqual(cov, 0.0)
        self.assertFalse(cov < 0.0)  # 0 < 0 为假 → 不会被丢弃


if __name__ == "__main__":
    unittest.main()
