"""Probe the configured LLM endpoint's per-call latency.

Useful when extraction feels slow: sends the real entity-identification style
prompt with reasoning enabled vs disabled and prints wall-clock times, so you
can see whether the model's reasoning pass is the bottleneck.

Usage:
    python scripts/llm_latency_probe.py [--calls N] [--model deepseek-v4-flash]
"""

import argparse
import json
import os
import sys
import time

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.services.sys_config_service import SysConfigService  # noqa: E402
from app.db.database import get_db  # noqa: E402


SYSTEM_PROMPT = (
    "你是一个精确的中文医学知识图谱提取助手。你的任务是列出文档中出现的全部实体名称。\n"
    "规则：\n"
    "1. 只从原文中提取，名称与原文表述一致，不要改写\n"
    "2. 去重，宁全勿缺\n"
    "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
)

USER_PROMPT = (
    "从下方文档证据中，列出所有属于「疾病」（Disease）类型的实体名称。"
    "如果文档包含多个，必须全部列出。\n"
    '返回格式：{"items": [{"name": "实体名称"}]}\n\n'
    "文档证据：\n"
    "高血压是最常见的心血管疾病，可导致脑卒中、冠心病、心力衰竭、慢性肾脏病、糖尿病等并发症。"
    "治疗药物包括他汀类、ACEI、ARB、钙拮抗剂。原发性醛固酮增多症是继发性高血压的常见原因。"
    "妊娠期高血压疾病包括妊娠合并慢性高血压、子痫前期、子痫。"
)


def probe_once(client: httpx.Client, url: str, key: str, model: str, thinking_disabled: bool) -> None:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT},
        ],
        "temperature": 0.0,
        "max_tokens": 2048,
        "response_format": {"type": "json_object"},
    }
    if thinking_disabled:
        payload["thinking"] = {"type": "disabled"}
    started = time.perf_counter()
    try:
        resp = client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload, timeout=240)
        elapsed = time.perf_counter() - started
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = (message.get("content") or "")[:100].replace("\n", " ")
        print(
            f"thinking={'OFF' if thinking_disabled else 'ON '} "
            f"status={resp.status_code} elapsed={elapsed:.1f}s "
            f"finish={choice.get('finish_reason')} "
            f"reasoning={bool(message.get('reasoning_content'))} "
            f"content={content!r}"
        )
    except Exception as exc:  # noqa: BLE001 - diagnostic script
        elapsed = time.perf_counter() - started
        print(f"thinking={'OFF' if thinking_disabled else 'ON '} elapsed={elapsed:.1f}s ERROR: {type(exc).__name__}: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=1, help="times to repeat each mode")
    parser.add_argument("--model", default="", help="override model name")
    args = parser.parse_args()

    settings = get_settings()
    configs = SysConfigService(get_db()).get_all_configs()
    url = configs.get("llm_api_url") or settings.llm_api_url
    key = configs.get("llm_api_key") or settings.llm_api_key
    model = args.model or configs.get("llm_model") or settings.llm_model
    if not url or not key:
        raise SystemExit("llm_api_url / llm_api_key not configured")

    print(f"endpoint={url}\nmodel={model}")
    with httpx.Client() as client:
        for _ in range(args.calls):
            probe_once(client, url, key, model, thinking_disabled=False)
            probe_once(client, url, key, model, thinking_disabled=True)


if __name__ == "__main__":
    main()
