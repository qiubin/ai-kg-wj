"""Dict identity mapping tests: label → TableNameEnum resolution."""

from __future__ import annotations

import unittest

from app.services.dict_identity import DICT_IDENTITIES, dict_identity_for, dict_properties


class DictIdentityTest(unittest.TestCase):
    def test_disease_maps_to_knowledge_disease(self):
        identity = dict_identity_for("Disease")
        assert identity is not None
        self.assertEqual(identity.dict_code, "KNOWLEDGE_DISEASE")
        self.assertEqual(identity.table, "K_DISEASE_DICT")
        self.assertEqual(identity.seq, "2")

    def test_standard_diagnosis_maps_to_icd10(self):
        identity = dict_identity_for("StandardDiagnosis")
        assert identity is not None
        self.assertEqual(identity.dict_code, "ICD10_DICT")
        self.assertEqual(identity.table, "K_ICD10_DICT")
        self.assertEqual(identity.seq, "7")

    def test_chinese_labels_normalized(self):
        for label in ("疾病", "药品项目", "检验项目", "手术项目"):
            self.assertIsNotNone(dict_identity_for(label), f"{label} 应有字典身份")
        self.assertEqual(dict_identity_for("药品项目").dict_code, "KNOWLEDGE_DRUG")

    def test_unmapped_label_returns_none(self):
        self.assertIsNone(dict_identity_for("Definition"))
        self.assertIsNone(dict_identity_for(""))
        self.assertIsNone(dict_identity_for("不存在的类"))

    def test_properties_payload_shape(self):
        props = dict_properties("Drug")
        self.assertEqual(
            props,
            {
                "dictCode": "KNOWLEDGE_DRUG",
                "dictTable": "K_DRUG_DICT",
                "dictName": "药品通用字典",
                "dictNo": "3",
            },
        )

    def test_all_identities_carry_four_fields(self):
        for label, identity in DICT_IDENTITIES.items():
            with self.subTest(label=label):
                self.assertTrue(identity.dict_code)
                self.assertTrue(identity.table)
                self.assertTrue(identity.name)
                self.assertTrue(identity.seq)


if __name__ == "__main__":
    unittest.main()
