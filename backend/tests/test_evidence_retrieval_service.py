import unittest

from app.services.evidence_retrieval_service import (
    EvidenceRetriever,
    FieldQuery,
    build_evidence_text,
)


class EvidenceRetrieverTest(unittest.TestCase):
    def setUp(self):
        self.chunks = [
            {
                "content": "高血压的治疗包括生活方式干预以及降压药物治疗。",
                "page_no": 40,
                "section_title": "高血压的治疗",
                "chunk_index": 2,
            },
            {
                "content": "常见症状可能包括头痛、眩晕和心悸。",
                "page_no": 12,
                "section_title": "症状",
                "chunk_index": 1,
            },
            {
                "content": "诊断需要结合诊室血压、家庭血压和动态血压监测。",
                "page_no": 20,
                "section_title": "诊断",
                "chunk_index": 3,
            },
            {
                "content": "治疗方案应根据危险分层进行个体化调整。",
                "page_no": 41,
                "section_title": "治疗原则",
                "chunk_index": 4,
            },
        ]

    def test_retrieves_only_top_three_relevant_chunks(self):
        retriever = EvidenceRetriever(self.chunks)
        field = FieldQuery("treatment", "治疗", "content", "治疗 treatment")

        results = retriever.retrieve(field, top_k=3)

        self.assertLessEqual(len(results), 3)
        self.assertEqual(results[0].page_no, 40)
        self.assertTrue(all("治疗" in item.content or "治疗" in item.section_title for item in results))

    def test_evidence_text_is_field_scoped_and_bounded(self):
        retriever = EvidenceRetriever(self.chunks)
        fields = [
            FieldQuery("treatment", "治疗", "content", "治疗"),
            FieldQuery("symptom", "症状", "content", "症状"),
        ]
        evidence = {field.field_id: retriever.retrieve(field, 3) for field in fields}

        text = build_evidence_text(fields, evidence, max_chars=1200)

        self.assertLessEqual(len(text), 1200)
        self.assertIn("目标字段 treatment｜治疗", text)
        self.assertIn("页码40", text)
        self.assertIn("目标字段 symptom｜症状", text)


if __name__ == "__main__":
    unittest.main()
