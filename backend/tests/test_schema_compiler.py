"""Tests for the L2 template layer: schema compilation + validation."""

import json
import unittest

from app.templating import (
    SchemaValidator,
    compile_document_meta_schema,
    compile_graph_schema,
    compile_knowledge_schema,
)

PAYLOAD = {
    "comment": "药品说明书",
    "properties": [
        {"id": "genericName", "label": "通用名", "constraint": "不超过50字",
         "example_value": "阿莫西林", "required": True},
        {"id": "otcFlag", "label": "是否OTC", "constraint": "取值为：是,否"},
    ],
    "catalog": [
        {"id": "summary", "label": "概述", "required": True},
        {"id": "indications", "label": "适应症"},
    ],
    "document_fields": [
        {"id": "version", "label": "版本号"},
        {"id": "publishOrg", "label": "发布机构"},
    ],
}


class SchemaCompilerTest(unittest.TestCase):
    def test_compiles_legacy_properties_with_constraints(self):
        compiled = compile_knowledge_schema(PAYLOAD)
        self.assertIsNotNone(compiled)
        schema = compiled["schema"]

        props = schema["properties"]["properties"]["properties"]
        self.assertEqual(props["genericName"]["maxLength"], 50)
        self.assertEqual(props["genericName"]["examples"], ["阿莫西林"])
        self.assertEqual(props["otcFlag"]["enum"], ["是", "否"])
        self.assertIn("genericName", schema["properties"]["properties"]["required"])

        content = schema["properties"]["content"]["properties"]
        self.assertEqual(content["indications"]["type"], "string")
        self.assertIn("summary", schema["properties"]["content"]["required"])

    def test_document_meta_compiled_once_with_full_schema(self):
        full = compile_knowledge_schema(PAYLOAD, include_document_meta=True)
        self.assertIn("document_meta", full["schema"]["properties"])
        self.assertIn("document_meta", full["schema"]["required"])

        segment = compile_knowledge_schema(PAYLOAD, include_document_meta=False)
        self.assertNotIn("document_meta", segment["schema"]["properties"])

        meta = compile_document_meta_schema(PAYLOAD)
        self.assertIn("version", meta["schema"]["properties"]["document_meta"]["properties"])

    def test_explicit_schema_wins_over_auto_compile(self):
        explicit = {"type": "object", "properties": {"custom": {"type": "string"}}, "required": ["custom"]}
        payload = {**PAYLOAD, "schema": explicit}
        compiled = compile_knowledge_schema(payload)
        self.assertEqual(compiled["schema"]["properties"], {"custom": {"type": "string"}})

    def test_empty_payload_returns_none(self):
        self.assertIsNone(compile_knowledge_schema({"comment": "x", "properties": [], "catalog": []}))

    def test_graph_schema_has_enum_constraints(self):
        compiled = compile_graph_schema(
            [{"classCode": "Disease"}, {"classCode": "Drug"}],
            [{"relationCode": "TREAT_WITH_DRUG"}],
        )
        node_item = compiled["schema"]["properties"]["nodes"]["items"]
        self.assertEqual(node_item["properties"]["label"]["enum"], ["Disease", "Drug"])
        rel_item = compiled["schema"]["properties"]["relationships"]["items"]
        self.assertEqual(rel_item["properties"]["type"]["enum"], ["TREAT_WITH_DRUG"])


class ValidatorTest(unittest.TestCase):
    def setUp(self):
        self.compiled = compile_knowledge_schema(PAYLOAD)
        self.validator = SchemaValidator(self.compiled)

    def test_valid_data_passes(self):
        data = {
            "document_meta": {"version": "2022", "publishOrg": "卫健委"},
            "properties": {"genericName": "阿莫西林", "otcFlag": "是"},
            "content": {"summary": "概述内容", "indications": "适应症内容"},
        }
        self.assertEqual(self.validator.validate(data), [])

    def test_missing_required_fields_reported(self):
        errors = self.validator.validate({"properties": {}, "content": {}})
        self.assertTrue(any("genericName" in e["message"] for e in errors))
        self.assertTrue(any("document_meta" in e["message"] for e in errors))

    def test_maxlength_violation_reported(self):
        errors = self.validator.validate({
            "document_meta": {"version": "", "publishOrg": ""},
            "properties": {"genericName": "x" * 60, "otcFlag": "是"},
            "content": {"summary": "s", "indications": "i"},
        })
        self.assertTrue(any("maxLength" in e["message"] or "50" in e["message"] for e in errors))

    def test_enum_violation_reported(self):
        errors = self.validator.validate({
            "document_meta": {"version": "", "publishOrg": ""},
            "properties": {"genericName": "阿莫西林", "otcFlag": "也许"},
            "content": {"summary": "s", "indications": "i"},
        })
        self.assertTrue(any("otcFlag" in e["path"] for e in errors))

    def test_repair_prompt_lists_errors(self):
        data = {
            "document_meta": {"version": "", "publishOrg": ""},
            "properties": {"otcFlag": "是"},
            "content": {"summary": "s", "indications": "i"},
        }
        errors = self.validator.validate(data)
        self.assertTrue(errors)
        prompt = SchemaValidator.repair_prompt(errors)
        self.assertIn("genericName", prompt)
        self.assertIn("修正", prompt)

    def test_parse_json_ignores_reasoning_text_and_unrelated_braces(self):
        result = SchemaValidator.parse_llm_json(
            '分析中出现了 {not-json}，最终结果如下：\n{"properties": {}, "content": {"summary": "有效"}}\n完成。'
        )
        self.assertEqual(result["content"]["summary"], "有效")

    def test_parse_json_accepts_fenced_and_string_wrapped_objects(self):
        fenced = SchemaValidator.parse_llm_json('```json\n{"content": {}}\n```')
        wrapped = SchemaValidator.parse_llm_json(json.dumps('{"content": {}}'))
        self.assertEqual(fenced, {"content": {}})
        self.assertEqual(wrapped, {"content": {}})


if __name__ == "__main__":
    unittest.main()
