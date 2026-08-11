import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.db.database import Database
from app.services.document_service import DocumentService
from app.services.rule_source_service import RuleSourceService

FLOW_TEMPLATE = {
    "nodeList": [
        {
            "id": "cond.1",
            "name": "诊断 等于 糖尿病",
            "type": "condition",
            "data": {"code": "DIAGNOSIS_ITEM", "value": "糖尿病"},
        },
        {
            "id": "res.1",
            "name": "禁忌类别 等于 绝对禁忌",
            "type": "result",
            "data": {"code": "TABU_TYPE", "value": "绝对禁忌", "description": ""},
        },
    ],
    "lineList": [{"from": "cond.1", "to": "res.1"}],
}


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return self

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class FakeOracleConn:
    def __init__(self, rows):
        self.cursor_obj = FakeCursor(rows)
        self.commits = 0

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeLob:
    """Mimics oracledb CLOB with .read()."""

    def __init__(self, text):
        self.text = text

    def read(self):
        return self.text


def make_rule(rule_id="rule-1", flow_content=None) -> tuple:
    """Row shape: (ID, RULE_NAME, CLASS_ID, FLOW_CONTENT)."""
    content = flow_content if flow_content is not None else json.dumps(FLOW_TEMPLATE, ensure_ascii=False)
    return (rule_id, "糖尿病-知识-绝对禁忌", "class-1", FakeLob(content))


class RuleSourceServiceTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            oracle_url="jdbc:oracle:thin:@192.168.4.25:1521:ORCL",
            oracle_user="zysys",
            oracle_password="1",
            file_base_url="http://192.168.8.94:5185",
        )
        settings.ensure_dirs()
        return settings

    def seed_document(self, db: Database, doc_id="doc-1") -> None:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, "糖尿病指南.md", "糖尿病指南", "text/markdown", "parsed",
                 "data/uploads/doc-1.md", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, NULL, NULL, 0, '{}', ?)",
                ("chunk-1", doc_id, "糖尿病指南",
                 "糖尿病是一组以高血糖为特征的疾病。绝对禁忌。", "2026-01-01T00:00:00Z"),
            )

    def make_service(self, tmp: str):
        settings = self.make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        doc_service = DocumentService(db, settings)
        service = RuleSourceService(db, settings, doc_service)
        return settings, db, doc_service, service

    def test_parse_dsn_converts_jdbc_sid(self):
        self.assertEqual(
            RuleSourceService._parse_dsn("jdbc:oracle:thin:@192.168.4.25:1521:ORCL"),
            "192.168.4.25:1521/ORCL",
        )
        self.assertIsNone(RuleSourceService._parse_dsn(None))
        self.assertEqual(RuleSourceService._parse_dsn("192.168.4.25:1521/ORCL"), "192.168.4.25:1521/ORCL")

    def test_build_source_url_uses_full_http_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            url = service._build_source_url({"file_path": r"data\uploads\doc-1.md"})
            self.assertEqual(url, "http://192.168.8.94:5185/files/doc-1.md")

    def test_build_source_url_falls_back_to_path_without_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            settings.file_base_url = ""
            url = service._build_source_url({"file_path": "data/uploads/doc-1.md"})
            self.assertEqual(url, "data/uploads/doc-1.md")
            self.assertEqual(service._build_source_url({"file_path": ""}), "")

    def test_fetch_rules_builds_scope_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            fake = FakeOracleConn([make_rule()])
            with patch.object(service, "_connect", return_value=fake):
                service.fetch_rules(rule_ids=["r1", "r2"], class_id="c1")
            sql, params = fake.cursor_obj.executed[0]
            self.assertIn("VALID_FLAG = 1", sql)
            self.assertIn("ID IN (:1, :2)", sql)
            self.assertIn("CLASS_ID = :3", sql)
            self.assertEqual(params, ["r1", "r2", "c1"])

    def test_fetch_rules_requires_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            with self.assertRaises(ValueError):
                service.fetch_rules(rule_ids=None, class_id=None)

    async def test_backfill_fills_only_missing_and_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            self.seed_document(db)
            # result 节点已有 sourceName，其余字段缺失
            flow = json.loads(json.dumps(FLOW_TEMPLATE))
            flow["nodeList"][1]["data"]["sourceName"] = "《已有指南》"
            fake = FakeOracleConn([make_rule(flow_content=json.dumps(flow, ensure_ascii=False))])

            async def fake_chat(user, system="", model=None, temperature=0.2, max_tokens=2048, json_mode=False, json_schema=None):
                return json.dumps(
                    {
                        "results": [
                            {
                                "ruleId": "rule-1",
                                "nodeId": "res.1",
                                "sourceName": "《糖尿病指南2024》",
                                "publishTime": "2024",
                                "sourceText": "糖尿病是一组以高血糖为特征的疾病。",
                            }
                        ]
                    },
                    ensure_ascii=False,
                )

            with patch.object(service, "_connect", return_value=fake):
                with patch.object(service.llm, "_chat", side_effect=fake_chat):
                    result = await service.backfill(doc_id="doc-1", rule_ids=["rule-1"])

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["updated"], 1)
            # 已有 sourceName 不覆盖，其余三个字段补齐
            self.assertEqual(result["field_counts"]["sourceName"], 0)
            self.assertEqual(result["field_counts"]["publishTime"], 1)
            self.assertEqual(result["field_counts"]["sourceText"], 1)
            self.assertEqual(result["field_counts"]["sourceUrl"], 1)
            self.assertEqual(fake.commits, 1)

            # 写回内容校验：已有值未被覆盖、缺失字段补齐、sourceUrl=file_path
            sql, params = fake.cursor_obj.executed[1]
            self.assertEqual(params[1], "rule-1")
            written = json.loads(params[0])
            node_data = written["nodeList"][1]["data"]
            self.assertEqual(node_data["sourceName"], "《已有指南》")
            self.assertEqual(node_data["publishTime"], "2024")
            self.assertEqual(node_data["sourceText"], "糖尿病是一组以高血糖为特征的疾病。")
            self.assertEqual(node_data["sourceUrl"], "http://192.168.8.94:5185/files/doc-1.md")
            # 非 result 节点（condition）未被改动
            self.assertNotIn("sourceName", written["nodeList"][0]["data"])

    async def test_backfill_skips_complete_rules_without_llm_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            self.seed_document(db)
            flow = json.loads(json.dumps(FLOW_TEMPLATE))
            for field in ("sourceName", "publishTime", "sourceText", "sourceUrl"):
                flow["nodeList"][1]["data"][field] = f"已有-{field}"
            fake = FakeOracleConn([make_rule(flow_content=json.dumps(flow, ensure_ascii=False))])
            with patch.object(service, "_connect", return_value=fake):
                with patch.object(service.llm, "_chat") as mock_chat:
                    result = await service.backfill(doc_id="doc-1", rule_ids=["rule-1"])
            mock_chat.assert_not_called()
            self.assertEqual(result["updated"], 0)
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(fake.commits, 0)

    async def test_backfill_skips_invalid_flow_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, doc_service, service = self.make_service(tmp)
            self.seed_document(db)
            fake = FakeOracleConn([make_rule(flow_content="not-json{{{")])
            with patch.object(service, "_connect", return_value=fake):
                with patch.object(service.llm, "_chat") as mock_chat:
                    result = await service.backfill(doc_id="doc-1", rule_ids=["rule-1"])
            mock_chat.assert_not_called()
            self.assertEqual(result["updated"], 0)
            self.assertEqual(len(result["failed"]), 1)
            self.assertIn("合法 JSON", result["failed"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
