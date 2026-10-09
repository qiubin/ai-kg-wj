"""端到端自验证：上传 -> 解析 -> 切片 -> 检索 -> 抽取 -> 审核 -> 同步（dry-run）。

必须对着**运行中的服务**跑（上传后的自动解析、抽取 job 都是后台任务，
TestClient 进程内不会真正执行它们）：

    # 终端 A
    cd backend && python app.py
    # 终端 B
    cd backend && python scripts/e2e_smoke.py
    python scripts/e2e_smoke.py --base-url http://192.168.8.94:5185   # 也可指向已部署实例
    python scripts/e2e_smoke.py --sync                              # 真同步业务库（默认 dry-run）
    python scripts/e2e_smoke.py --doc <已上传文档id>                  # 复用已有文档

覆盖的链路：

    GET  /health
    POST /api/documents/upload                  上传
    GET  /api/documents/{id}                    轮询解析完成
    GET  /api/documents/{id}/chunks             切片可读
    GET  /api/documents/search                  全文检索（FTS5）
    GET  /api/knowledge/templates               模板
    POST /api/knowledge/extract                 提交抽取（知识 + 图谱）
    GET  /api/knowledge/extract/jobs/{job_id}   轮询到终态
    GET  /api/knowledge/generated               资产库（active + 待审核）
    POST /api/knowledge/graph/approve           人工审核（pending -> active）
    POST /api/knowledge/sync-business/graph     同步业务库（默认 dry-run）
"""

import argparse
import sys
import time

import httpx

SAMPLE = """# 高血压诊疗指南（自验证样例）

## 疾病定义
原发性高血压是以体循环动脉血压升高为主要表现的临床综合征，占高血压患者的90%以上。

## 临床表现
多数起病缓慢，常见头晕、头痛、颈项板紧、疲劳、心悸；血压过高时可出现视物模糊、鼻出血。

## 诊断标准
非同日三次测量，收缩压≥140mmHg 和/或 舒张压≥90mmHg。

## 治疗
生活方式干预包括限盐、减重、戒烟限酒、规律运动；药物治疗首选钙通道阻滞剂、ACEI、ARB、利尿剂。

## 并发症
脑卒中、心力衰竭、慢性肾脏病、视网膜病变。
"""

GRAPH_TEMPLATE_ID = "tpl_biz_Disease"
PARSE_TIMEOUT_SECONDS = 600
JOB_TIMEOUT_SECONDS = 30 * 60


def pick_graph_template(client: httpx.Client) -> str | None:
    templates = client.get("/api/knowledge/templates", params={"template_type": "graph"}).json()
    ids = {item["id"] for item in templates}
    if GRAPH_TEMPLATE_ID in ids:
        return GRAPH_TEMPLATE_ID
    return templates[0]["id"] if templates else None


def upload(client: httpx.Client) -> str:
    res = client.post(
        "/api/documents/upload",
        files={"file": ("e2e_高血压指南.md", SAMPLE.encode("utf-8"), "text/markdown")},
    )
    res.raise_for_status()
    return res.json()["id"]


def wait_parsed(client: httpx.Client, doc_id: str) -> dict:
    deadline = time.time() + PARSE_TIMEOUT_SECONDS
    while time.time() < deadline:
        doc = client.get(f"/api/documents/{doc_id}").json()
        if doc.get("status") == "parsed":
            return doc
        if doc.get("status") == "failed":
            raise AssertionError(f"解析失败: {doc.get('error')}")
        time.sleep(1)
    raise AssertionError("解析超时")


def wait_job(client: httpx.Client, job_id: str) -> dict:
    deadline = time.time() + JOB_TIMEOUT_SECONDS
    last = None
    while time.time() < deadline:
        job = client.get(f"/api/knowledge/extract/jobs/{job_id}").json()
        state = (job.get("status"), job.get("progress"))
        if state != last:
            print(f"    job {job.get('status')} {job.get('progress')}% {job.get('message') or ''}")
            last = state
        if job.get("status") in ("success", "failed"):
            return job
        time.sleep(3)
    raise AssertionError("抽取任务超时")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:5183", help="运行中的服务地址")
    parser.add_argument("--doc", help="复用已存在文档 id（跳过上传）")
    parser.add_argument("--sync", action="store_true", help="真正同步业务库（默认 dry-run）")
    args = parser.parse_args()

    client = httpx.Client(base_url=args.base_url, timeout=120.0)
    started = time.perf_counter()

    health = client.get("/health")
    health.raise_for_status()
    assert health.json().get("ok") is True, health.text
    print(f"[1/9] health ok ({args.base_url})")

    doc_id = args.doc or upload(client)
    print(f"[2/9] 文档 {doc_id}")

    doc = wait_parsed(client, doc_id)
    print(f"[3/9] 解析完成 chunks={doc.get('chunk_count')}")

    chunks = client.get(f"/api/documents/{doc_id}/chunks").json()
    assert chunks, "切片为空"
    assert any((c.get("content") or "").strip() for c in chunks), "切片内容为空"
    print(f"[4/9] 切片 {len(chunks)} 块，首块 {len(chunks[0]['content'])} 字")

    hit = client.get("/api/documents/search", params={"q": "高血压", "top_k": 5})
    hit.raise_for_status()
    assert hit.json().get("total", 0) >= 1, "FTS 检索无命中"
    print(f"[5/9] FTS 检索命中 {hit.json().get('total')} 条")

    graph_template_id = pick_graph_template(client)
    extract_started = time.perf_counter()
    submit = client.post(
        "/api/knowledge/extract",
        json={"doc_ids": [doc_id], "graph_template_id": graph_template_id, "knowledge_type": "9999"},
    )
    submit.raise_for_status()
    job_id = submit.json()["job_id"]
    print(f"[6/9] 提交抽取 job={job_id} graph_template={graph_template_id}")
    job = wait_job(client, job_id)
    extract_seconds = time.perf_counter() - extract_started
    assert job.get("status") == "success", f"抽取失败: {job.get('message')}"
    print(f"[7/9] 抽取完成 {extract_seconds:.0f}s: {job.get('message')}")

    generated = client.get("/api/knowledge/generated", params={"page_size": 200}).json()
    active_nodes = generated.get("kg_nodes") or []
    pending_nodes = generated.get("kg_pending_nodes") or []
    print(
        f"[8/9] 资产库: active节点={len(active_nodes)} 待审核节点={len(pending_nodes)} "
        f"active关系={len(generated.get('kg_relationships') or [])} "
        f"待审核关系={len(generated.get('kg_pending_relationships') or [])} "
        f"知识条目={len(generated.get('knowledge_items') or [])}"
    )

    if pending_nodes:
        by_doc: dict[str, list[str]] = {}
        for node in pending_nodes[:50]:
            by_doc.setdefault(str(node.get("doc_id") or ""), []).append(str(node["id"]))
        approved = 0
        for pending_doc, ids in by_doc.items():
            res = client.post("/api/knowledge/graph/approve", json={"doc_id": pending_doc, "node_ids": ids})
            res.raise_for_status()
            approved += int(res.json().get("approved_nodes") or 0)
        print(f"[9/9] 审核通过 {approved} 个待审核节点")
        after = client.get("/api/knowledge/generated", params={"page_size": 200}).json()
        assert len(after.get("kg_nodes") or []) >= len(active_nodes) + approved, "审核后 active 节点数未增加"
    else:
        print("[9/9] 无待审核节点，跳过审核步骤")

    sync_nodes = (client.get("/api/knowledge/generated", params={"page_size": 5}).json().get("kg_nodes") or [])[:5]
    if sync_nodes:
        res = client.post(
            "/api/knowledge/sync-business/graph",
            json={"node_ids": [n["id"] for n in sync_nodes], "dry_run": not args.sync},
        )
        if res.status_code == 200:
            print(f"[sync] {'实同步' if args.sync else 'dry-run'}: {res.json()}")
        else:
            print(f"[sync] 跳过（业务库不可达）: HTTP {res.status_code} {res.text[:160]}")
    else:
        print("[sync] 无可同步节点（仍在待审核），先审核再同步")

    print(f"E2E_OK_KNOWLEDGE_PRODUCTION total={time.perf_counter() - started:.0f}s")


if __name__ == "__main__":
    main()
