from pathlib import Path
import sys

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.main import app


def main() -> None:
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200 and health.json()["ok"] is True, health.text

    content = """# 糖尿病诊疗指南

## 二甲双胍禁忌
糖尿病患者使用二甲双胍时，需要关注肾功能。严重肾功能不全患者应避免使用二甲双胍。

## 高血压用药
高血压患者需要按医嘱使用降压药。
""".encode("utf-8")

    upload = client.post(
        "/api/documents/upload",
        files={"file": ("糖尿病诊疗指南.md", content, "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    doc_id = upload.json()["id"]

    parse = client.post(f"/api/documents/{doc_id}/parse")
    assert parse.status_code == 200, parse.text
    assert parse.json()["chunk_count"] >= 1, parse.text

    index = client.post(f"/api/documents/{doc_id}/index")
    assert index.status_code == 200, index.text
    assert index.json()["indexed_count"] >= 1, index.text

    # Verify knowledge templates API
    templates = client.get("/api/knowledge/templates")
    assert templates.status_code == 200, templates.text

    # Verify crawler API
    tasks = client.get("/api/crawler/tasks")
    assert tasks.status_code == 200, tasks.text

    print("E2E_OK_KNOWLEDGE_PRODUCTION")


if __name__ == "__main__":
    main()
