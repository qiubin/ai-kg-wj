"""端到端测试：上传 → 解析 → 知识抽取 → 图谱抽取，验证多模型路由生效。

运行真实 LLM 调用（Coding Plan 套餐），输出实际使用的模型与抽取结果。
"""
import logging
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("e2e-extract")

from app.main import app  # noqa: E402

DOC_CONTENT = """# 糖尿病诊疗指南

## 概述
糖尿病是一种以高血糖为特征的慢性代谢性疾病。1型糖尿病多见于青少年，2型糖尿病占90%以上。

## 病因
2型糖尿病的主要病因包括胰岛素抵抗和胰岛β细胞功能减退。遗传因素、肥胖、缺乏运动是重要危险因素。

## 临床表现
典型症状为多饮、多尿、多食和体重下降，即"三多一少"。部分患者可出现视力模糊、乏力、伤口愈合缓慢。

## 诊断
空腹血糖≥7.0mmol/L或餐后2小时血糖≥11.1mmol/L可诊断糖尿病。糖化血红蛋白HbA1c≥6.5%也可作为诊断标准。

## 治疗
糖尿病治疗首选生活方式干预，包括饮食控制和运动。口服药物常用二甲双胍，可抑制肝糖输出、改善胰岛素敏感性。胰岛素适用于1型糖尿病及口服药控制不佳的2型糖尿病。

## 并发症
糖尿病常见并发症包括糖尿病肾病、糖尿病视网膜病变、糖尿病足和心脑血管疾病。
"""


def main() -> None:
    client = TestClient(app)

    # 1) health
    assert client.get("/health").status_code == 200

    # 2) upload + parse
    upload = client.post(
        "/api/documents/upload",
        files={"file": ("糖尿病诊疗指南.md", DOC_CONTENT.encode("utf-8"), "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    doc_id = upload.json()["id"]
    logger.info(">> uploaded doc_id=%s", doc_id)

    parse = client.post(f"/api/documents/{doc_id}/parse")
    assert parse.status_code == 200, parse.text
    logger.info(">> parsed chunk_count=%s", parse.json()["chunk_count"])

    # 3) knowledge + graph extraction (knowledge & graph run in parallel via LLM)
    logger.info(">> calling /api/knowledge/extract (doubao-seed-2.0-pro expected)...")
    resp = client.post(
        "/api/knowledge/extract",
        json={
            "doc_id": doc_id,
            "knowledge_template_id": "786d47f4-4471-4037-abd3-4207fff9bfd4",  # 疾病知识
            "graph_template_id": "tpl_1d5075531847",  # 疾病 图谱模型
            "knowledge_type": "9999",
        },
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()
    logger.info(">> extract result: %s", result)
    assert result["status"] == "success", result
    assert result["section_count"] >= 1, result
    assert result["node_count"] >= 1, result

    # 4) verify persisted data
    gen = client.get("/api/knowledge/generated?page_size=5").json()
    items = gen.get("knowledge_items", [])
    pending_nodes = gen.get("kg_pending_nodes", [])
    pending_rels = gen.get("kg_pending_relationships", [])
    logger.info(">> generated: knowledge_items=%d pending_nodes=%d pending_rels=%d",
                len(items), len(pending_nodes), len(pending_rels))
    assert any(i["doc_id"] == doc_id for i in items), "knowledge item not persisted"
    assert pending_nodes, "no pending graph nodes"

    # 5) cleanup test doc
    cleanup = client.delete(f"/api/documents/{doc_id}")
    assert cleanup.status_code == 200, cleanup.text
    logger.info(">> cleanup cascade=%s", cleanup.json().get("cascade"))

    print("E2E_OK_ROUTED_EXTRACT")


if __name__ == "__main__":
    main()