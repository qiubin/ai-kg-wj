"""Benchmark graph entity identification: section-based vs single-call.

Runs both strategies against one real document and prints entity counts and
wall-clock times, so the recall/speed gain of the section-based identify is
measured instead of guessed.

Usage:
    python scripts/bench_graph_identify.py doc_040f0f719a33
"""

import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.services.evidence_retrieval_service_v2 import (  # noqa: E402
    EvidenceRetriever,
    FieldQuery,
    build_evidence_text,
)
from app.services.knowledge_center_service import KnowledgeCenterService  # noqa: E402
from app.templating import SchemaValidator  # noqa: E402


OLD_SYSTEM = (
    "你是一个精确的中文医学知识图谱提取助手。你的任务是列出文档中出现的全部实体名称。\n"
    "规则：\n"
    "1. 只从原文中提取，名称与原文表述一致，不要改写\n"
    "2. 去重，宁全勿漏\n"
    "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
)


def parse_names(data: dict) -> list[str]:
    candidates = data.get("items") or data.get("entities") or data.get("names") or []
    names: list[str] = []
    for candidate in candidates if isinstance(candidates, list) else []:
        if isinstance(candidate, dict):
            name = str(candidate.get("name") or candidate.get("value") or "").strip()
        else:
            name = str(candidate).strip()
        if name:
            names.append(name)
    return names


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("doc_id")
    args = parser.parse_args()

    settings = get_settings()
    db = get_db()
    service = KnowledgeCenterService(db, settings)
    text, title = service._document_text(args.doc_id)
    template = service.get_template("tpl_1d5075531847")
    node_classes = template["payload"]["node_classes"]
    model = service.llm.model_for()
    print(f"doc={args.doc_id} title={title} chars={len(text)} model={model}")

    # NEW: section-based identification (parallel small calls)
    started = time.perf_counter()
    entities = await service._identify_graph_entities(text, node_classes, model)
    new_elapsed = time.perf_counter() - started
    print(f"\n[NEW section-based] entities={len(entities)} elapsed={new_elapsed:.1f}s")
    print("  sample:", [e["name"] for e in entities[:10]])

    # OLD: single call over top-50 retrieved evidence (10k char cap)
    chunks = service._retrieval_chunks(args.doc_id, text)
    retriever = EvidenceRetriever(chunks)
    nc = node_classes[0]
    class_code = str(nc.get("classCode") or "")
    class_name = str(nc.get("className") or "")
    broad = FieldQuery(
        class_code, class_name, "property",
        f"{class_name} {class_code} 检查 检验 治疗 疾病 药物 名称 定义",
    )
    evidence = retriever.retrieve(broad, top_k=50)
    source = build_evidence_text(
        [broad], {class_code: evidence},
        settings.llm_retrieval_max_context_chars,
    )
    prompt = (
        f"从下方文档证据中，列出所有属于「{class_name}」（{class_code}）类型的实体名称。"
        f"如果文档包含多个，必须全部列出。\n\n"
        f'返回格式：{{"items": [{{"name": "实体名称"}}]}}\n\n'
        f"文档证据：\n{source}"
    )
    started = time.perf_counter()
    try:
        result_text = await service.llm._chat(
            prompt, system=OLD_SYSTEM, model=model, temperature=0.0,
            max_tokens=2048, json_mode=True,
        )
        old_elapsed = time.perf_counter() - started
        names = parse_names(SchemaValidator.parse_llm_json(result_text))
        print(f"\n[OLD single-call ] entities={len(names)} elapsed={old_elapsed:.1f}s")
        print("  sample:", names[:10])
    except Exception as exc:  # noqa: BLE001 - benchmark must complete
        old_elapsed = time.perf_counter() - started
        names = []
        print(f"\n[OLD single-call ] FAILED after {old_elapsed:.1f}s: {type(exc).__name__}: {exc}")

    new_names = {e["name"] for e in entities}
    only_new = sorted(new_names - set(names))
    only_old = sorted(set(names) - new_names)
    print(f"\nrecall delta: only in NEW={len(only_new)} only in OLD={len(only_old)}")
    if only_new:
        print("  new-only sample:", only_new[:15])
    if only_old:
        print("  old-only sample:", only_old[:15])


if __name__ == "__main__":
    asyncio.run(main())
