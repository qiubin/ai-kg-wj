"""回归：sync_rules 每条规则 SAVEPOINT 原子性。

2026-11 业务同步评审：一条规则 = 头 INSERT/UPDATE + DELETE 叶子 + N 叶
INSERT 多语句序列；原先逐条 try/catch + 末尾统一 commit，叶 INSERT 失败后
已执行部分仍落库 → Oracle 出现缺叶规则。本文件验证：叶 INSERT 抛异常时
该规则的头写入与 DELETE 被回滚（ROLLBACK TO SAVEPOINT），后续规则继续
同步，返回 failed 含该条。
"""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.business_sync_service import BusinessSyncService

NOW = "2026-01-01T00:00:00Z"


class SavepointCursor:
    def __init__(self, conn):
        self.conn = conn
        self.executed = []
        self.rowcount = 1

    def execute(self, sql, params=None):
        if params is not None and isinstance(params, (list, tuple)):
            placeholders = re.findall(r":\w+", sql)
            if placeholders and len(placeholders) != len(params):
                raise ValueError(f"DPY-4009: {len(placeholders)} binds required, {len(params)} given")
        upper = sql.strip().upper()
        if upper.startswith("SAVEPOINT"):
            self.executed.append((sql, None))
            self.conn.savepoint()
        elif "ROLLBACK TO SAVEPOINT" in upper:
            self.executed.append((sql, None))
            self.conn.rollback_to_savepoint()
        elif "RELEASE SAVEPOINT" in upper:
            self.executed.append((sql, None))
        elif "INSERT INTO ZYCDSS.KG_RULE_LEAVES" in sql and self.conn.leaf_fail_rule_id and \
                params and str(params[1]) == self.conn.leaf_fail_rule_id:
            # 模拟叶 INSERT 失败（先记录已执行语句，再抛错）
            self.executed.append((sql, list(params)))
            self.conn.log.append((sql, list(params)))
            raise RuntimeError("ORA-00001: unique constraint violated on KG_RULE_LEAVES")
        else:
            self.executed.append((sql, list(params) if isinstance(params, (list, tuple)) else params))
            self.conn.log.append((sql, list(params) if isinstance(params, (list, tuple)) else params))
        return self

    def fetchone(self):
        return self.conn.next_single()

    def fetchall(self):
        return self.conn.next_many()


class SavepointOracleConn:
    """支持 SAVEPOINT 语义的 Oracle 桩：rollback 截断 savepoint 后的语句。"""

    def __init__(self, fetchone_results=(), fetchall_results=(), leaf_fail_rule_id=None):
        self._fetchone_results = list(fetchone_results)
        self._fetchall_results = list(fetchall_results)
        self.cursor_obj = SavepointCursor(self)
        self.commits = 0
        self.log = []          # 模拟的已执行（未回滚）语句
        self._sp = None
        self.leaf_fail_rule_id = leaf_fail_rule_id

    def savepoint(self):
        self._sp = len(self.log)

    def rollback_to_savepoint(self):
        assert self._sp is not None, "ROLLBACK without SAVEPOINT"
        self.log = self.log[: self._sp]

    def next_single(self):
        return self._fetchone_results.pop(0) if self._fetchone_results else None

    def next_many(self):
        return self._fetchall_results.pop(0) if self._fetchall_results else []

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def close(self):
        pass


class SyncRulesSavepointTest(unittest.TestCase):
    def make_seeded_service(self, tmp: str):
        settings = Settings(
            data_dir=Path(tmp), upload_dir=Path(tmp) / "uploads", parsed_dir=Path(tmp) / "parsed",
            sqlite_path=Path(tmp) / "sqlite" / "test.db",
            neo4j_uri="", neo4j_user="", neo4j_password="",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        # 建表依赖：RuleGenerationService 负责 generated_rules 表初始化
        from app.services.rule_generation_service import RuleGenerationService

        RuleGenerationService(db)
        from app.services.knowledge_center_service import KnowledgeCenterService
        from app.services.basis_standard_service import BasisStandardService

        KnowledgeCenterService(db, Settings(sqlite_path=db.path, data_dir=Path(db.path).parent,
                                            upload_dir=Path(db.path).parent, parsed_dir=Path(db.path).parent))
        BasisStandardService(db)
        service = BusinessSyncService(db, settings)
        # 两条规则：kgrule_bad 叶 INSERT 失败，kgrule_ok 正常
        now = utc_now()
        with db.connect() as conn:
            for rid, name in (("kgrule_bad", "坏规则"), ("kgrule_ok", "好规则")):
                cond = {"type": "and", "min_hit": 1, "leaves": [
                    {"lab_code": "CTN", "lab_name": "肌钙蛋白",
                     "judgment": {"kind": "direction", "direction": "POS"}},
                ]}
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                    "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                    "test_case_json, status, content_hash, created_at, updated_at) "
                    "VALUES (?, 'doc1', 'I21.0', '急性心肌梗死', 'combination', ?, 1, "
                    "?, '[]', '[]', '', 'null', 'active', ?, ?, ?)",
                    (rid, json.dumps(cond, ensure_ascii=False), f"dk_{rid}", f"h_{rid}", now, now),
                )
        return db, service

    def test_leaf_failure_rolls_back_rule_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_seeded_service(tmp)
            fake = SavepointOracleConn(
                fetchone_results=[None, None],  # 两条规则均不存在 → INSERT 头
                fetchall_results=[[]],          # 失效扫描无旧行
                leaf_fail_rule_id="kgrule_bad",
            )
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_rules()

            # 失败规则进入 failed，好规则正常计数
            self.assertEqual([f["id"] for f in result["failed"]], ["kgrule_bad"])
            self.assertEqual(result["inserted"], 1)

            log_sql = [(s, p) for s, p in fake.log]
            # 坏规则：头 INSERT 与 DELETE 叶子均被 ROLLBACK TO SAVEPOINT 撤销
            self.assertFalse(any(
                "INSERT INTO ZYCDSS.KG_RULES" in s and p and p[0] == "kgrule_bad"
                for s, p in log_sql))
            self.assertFalse(any(
                "DELETE FROM ZYCDSS.KG_RULE_LEAVES" in s and p and p[0] == "kgrule_bad"
                for s, p in log_sql))
            # 好规则完整落库（头 INSERT + DELETE + 叶 INSERT），末尾统一 commit
            self.assertTrue(any(
                "INSERT INTO ZYCDSS.KG_RULES" in s and p and p[0] == "kgrule_ok"
                for s, p in log_sql))
            self.assertTrue(any(
                "INSERT INTO ZYCDSS.KG_RULE_LEAVES" in s and p and p[1] == "kgrule_ok"
                for s, p in log_sql))
            self.assertEqual(fake.commits, 1)

    def test_success_keeps_savepoint_without_release(self):
        """成功写入后不再执行 RELEASE SAVEPOINT（oracledb thin 模式下该语句每次都报 ORA-00900）：
        同名 SAVEPOINT 在下一条规则前重建、事务提交时都会自动释放，不需要单独释放。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_seeded_service(tmp)
            fake = SavepointOracleConn(fetchone_results=[None, None], fetchall_results=[[]])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_rules()
            self.assertEqual(result["failed"], [])
            self.assertEqual(result["inserted"], 2)
            all_sql = [s for s, _ in fake.cursor_obj.executed]
            self.assertEqual(all_sql.count("SAVEPOINT sp_rule"), 2)
            self.assertEqual(sum("RELEASE SAVEPOINT" in s for s in all_sql), 0)
            self.assertEqual(sum("ROLLBACK TO SAVEPOINT" in s for s in all_sql), 0)


if __name__ == "__main__":
    unittest.main()
