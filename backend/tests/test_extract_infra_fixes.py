"""抽取/基础设施低危清理回归：救援误杀、list_pending 截断、strict 嵌套 required。

回归背景：
1) _rescue_stale_jobs 原先无条件把所有 running/parsing/extracting 置 failed，
   多 worker 部署下会误杀其他进程正在跑的任务——改为只结算心跳过期（15 分钟）的。
2) list_pending 原先静默 LIMIT 200 截断——改为返回 total/has_more。
3) compile_graph_schema 的嵌套 properties 对象缺 required 数组，OpenAI strict
   模式要求所有对象枚举 required，缺了会被 400 拒绝。
"""

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.ai_review_service import AiReviewService
from app.services.task_service import TaskService
from app.clients.llm_client import LLMClient
from app.services.knowledge_center_service import KnowledgeCenterService
from app.templating.schema_compiler import compile_graph_schema


def _make_db(root: Path) -> Database:
    db = Database(root / "test.db")
    return db


def test_rescue_skips_fresh_running_jobs(tmp_path):
    """心跳未过期（updated_at 在 15 分钟内）的 running 任务不被救援误杀。"""
    db = _make_db(tmp_path)
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                id TEXT PRIMARY KEY, doc_id TEXT NOT NULL,
                knowledge_template_id TEXT, graph_template_id TEXT,
                knowledge_type TEXT DEFAULT '9999', status TEXT NOT NULL,
                message TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """
        )
        fresh = utc_now()
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs(id, doc_id, status, created_at, updated_at) "
            "VALUES ('fresh', 'd1', 'running', ?, ?)", (fresh, fresh),
        )
    TaskService._rescue_done = True  # 跳过构造期救援，手动调用被测方法
    service = TaskService.__new__(TaskService)
    service.db = db
    service._rescue_stale_jobs()
    with db.connect() as conn:
        row = conn.execute("SELECT status FROM knowledge_extraction_jobs WHERE id = 'fresh'").fetchone()
    assert row["status"] == "running"


def test_rescue_settles_expired_running_jobs(tmp_path):
    """心跳过期（updated_at 早于 15 分钟前）且在跑的任务被结算为 failed。"""
    db = _make_db(tmp_path)
    stale = (datetime.utcnow() - timedelta(minutes=30)).isoformat(timespec="seconds") + "Z"
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                id TEXT PRIMARY KEY, doc_id TEXT NOT NULL,
                knowledge_template_id TEXT, graph_template_id TEXT,
                knowledge_type TEXT DEFAULT '9999', status TEXT NOT NULL,
                message TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """
        )
        for jid, status in (("j-stale", "running"), ("j-stale2", "extracting")):
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, status, created_at, updated_at) "
                "VALUES (?, 'd1', ?, ?, ?)", (jid, status, stale, stale),
            )
    TaskService._rescue_done = True
    service = TaskService.__new__(TaskService)
    service.db = db
    service._rescue_stale_jobs()
    with db.connect() as conn:
        rows = {
            r["id"]: r["status"]
            for r in conn.execute("SELECT id, status FROM knowledge_extraction_jobs")
        }
    assert rows == {"j-stale": "failed", "j-stale2": "failed"}


def _review_env(root: Path):
    db = Database(root / "review.db")
    settings = Settings(_env_file=None, data_dir=root, sqlite_path=db.path,
                        upload_dir=root / "u", parsed_dir=root / "p")
    kcs = KnowledgeCenterService(db, settings)
    kcs.ensure_tables()
    return AiReviewService(db, LLMClient(settings, kcs.sys_config)), db


def test_list_pending_reports_totals_and_has_more(tmp_path):
    """先 COUNT 再 LIMIT：total_nodes/total_rels/has_more 正确反映截断。"""
    with tempfile.TemporaryDirectory() as d:
        service, db = _review_env(Path(d))
        now = utc_now()
        with db.connect() as conn:
            for i in range(5):
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
                    "created_at, updated_at) VALUES (?, 'd1', 'Disease', ?, '{}', 'pending', ?, ?)",
                    (f"n{i}", f"病{i}", now, now),
                )
            for i in range(3):
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, "
                    "end_node_id, end_node_name, relation_type, relation_name, properties_json, "
                    "status, created_at, updated_at) "
                    "VALUES (?, 'd1', 'n0', '病0', 'n1', '病1', 'T', 't', '{}', 'pending', ?, ?)",
                    (f"r{i}", now, now),
                )
        small = service.list_pending("d1", limit=2)
        assert small["total_nodes"] == 5
        assert small["total_rels"] == 3
        assert small["has_more"] is True
        assert len(small["nodes"]) == 2
        full = service.list_pending("d1", limit=200)
        assert full["total_nodes"] == 5
        assert full["has_more"] is False
        assert len(full["nodes"]) == 5


def test_compile_graph_schema_strict_nested_required():
    """strict 模式：节点/边 properties 子对象补 required（全部属性键），
    relationships[].properties 进顶层 required。"""
    node_classes = [
        {
            "classCode": "Disease", "className": "疾病",
            "properties": [
                {"code": "icd", "label": "ICD 编码"},
                {"code": "stage", "label": "分期"},
            ],
        },
    ]
    relation_templates = [
        {
            "relationCode": "TREATS",
            "sourceClassCode": "Disease", "targetClassCode": "Drug",
            "rel_properties": [
                {"code": "dose", "name": "剂量", "type": "string"},
            ],
        },
    ]
    wrapped = compile_graph_schema(node_classes, relation_templates)
    assert wrapped["strict"] is True
    schema = wrapped["schema"]

    node_item = schema["properties"]["nodes"]["items"]
    node_props_obj = node_item["properties"]["properties"]
    assert set(node_props_obj["required"]) == {"icd", "stage"}

    rel_item = schema["properties"]["relationships"]["items"]
    assert "properties" in rel_item["required"]
    edge_props_obj = rel_item["properties"]["properties"]
    assert "dose" in edge_props_obj["required"]
    assert set(edge_props_obj["required"]) == set(edge_props_obj["properties"].keys())

    # 顶层与其余对象也必须枚举 required（strict 全键要求不回归）。
    assert set(schema["required"]) == {"nodes", "relationships"}
    assert set(node_item["required"]) >= {"label", "name"}
    assert set(rel_item["required"]) >= {"start", "type", "end"}
    meta_obj = schema["properties"]["nodes"]
    assert set(node_props_obj["required"]) == set(node_props_obj["properties"].keys())
    assert meta_obj["type"] == "array"
