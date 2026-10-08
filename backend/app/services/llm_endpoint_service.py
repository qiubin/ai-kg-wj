"""LLM 端点协议适配层。

只做一件事：把「Base URL + API 格式」拼成供应商真实端点，并按协议转换请求与
响应。之前代码把用户填的 Base URL 当完整端点直接 POST，请求落到服务商根路径
（返回 HTML 后台首页），抽取必然失败——这里修掉根因。

支持三种线上协议：
- openai    ：Chat Completions —— {base}/v1/chat/completions
- anthropic ：Messages         —— {base}/v1/messages
- responses ：Responses        —— {base}/v1/responses

Base URL 与旧版完整端点两种写法都兼容：例如
- http://192.168.3.77:13000            -> http://192.168.3.77:13000/v1/chat/completions
- https://api.deepseek.com             -> https://api.deepseek.com/v1/chat/completions
- https://ark.../api/coding/v3/chat/completions -> 原样保留
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from pydantic import BaseModel

DEFAULT_FORMAT = "openai"

# `/v1`、`/v3`、`/v4`、`/v1beta` 之类的版本段（出现在 Base URL 末尾时）
_VERSION_SUFFIX = re.compile(r"/v\d+[a-z]*$")

API_FORMATS: dict[str, dict[str, str]] = {
    "openai": {
        "label": "Chat Completions (/chat/completions)",
        "tail": "/chat/completions",
        "models_tail": "/models",
        "auth": "bearer",
    },
    "anthropic": {
        "label": "Anthropic Messages (/v1/messages)",
        "tail": "/messages",
        "models_tail": "/models",
        "auth": "x-api-key",
    },
    "responses": {
        "label": "Responses (/responses)",
        "tail": "/responses",
        "models_tail": "/models",
        "auth": "bearer",
    },
}


class LLMEndpoint(BaseModel):
    """一处 LLM 服务的生效连接参数（页面配置优先，其次 env）。"""

    base_url: str = ""
    api_key: str = ""
    api_format: str = DEFAULT_FORMAT


def normalize_format(value: str | None) -> str:
    fmt = (value or "").strip().lower()
    return fmt if fmt in API_FORMATS else DEFAULT_FORMAT


def api_format_options() -> list[dict[str, str]]:
    return [{"value": key, "label": spec["label"]} for key, spec in API_FORMATS.items()]


def _join(base_url: str, tail: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("LLM Base URL 为空")
    if base.endswith(tail):
        return base
    # 已有版本段（/v1、/v3、/v4、/v1beta…）说明 API 根已带版本，直接接尾路径。
    # 兼容 Ark coding plan（/api/coding/v3）、智谱 v4（/api/paas/v4）等非 /v1 根路径。
    if _VERSION_SUFFIX.search(base):
        return base + tail
    return base + "/v1" + tail


def build_endpoint(endpoint: LLMEndpoint) -> str:
    """完整请求端点（对话/抽取用）。"""
    fmt = API_FORMATS[normalize_format(endpoint.api_format)]
    return _join(endpoint.base_url, fmt["tail"])


def models_endpoint(endpoint: LLMEndpoint) -> str:
    fmt = API_FORMATS[normalize_format(endpoint.api_format)]
    return _join(endpoint.base_url, fmt["models_tail"])


def auth_headers(endpoint: LLMEndpoint) -> dict[str, str]:
    fmt = API_FORMATS[normalize_format(endpoint.api_format)]
    headers = {"Content-Type": "application/json"}
    key = (endpoint.api_key or "").strip()
    if key and fmt["auth"] == "x-api-key":
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


# ── 请求构建 / 响应解析 ──


def build_request(
    endpoint: LLMEndpoint,
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    json_mode: bool = False,
    json_schema: dict[str, Any] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Return (url, headers, payload) for the configured protocol."""
    url = build_endpoint(endpoint)
    headers = auth_headers(endpoint)
    fmt = normalize_format(endpoint.api_format)

    if fmt == "anthropic":
        system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m for m in messages if m.get("role") != "system"],
            "max_tokens": max_tokens,
            "temperature": min(max(float(temperature), 0.0), 1.0),
        }
        if system:
            payload["system"] = system
        return url, headers, payload

    if fmt == "responses":
        instructions = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
        payload = {
            "model": model,
            "input": [m for m in messages if m.get("role") != "system"],
            "max_output_tokens": max_tokens,
            "temperature": temperature,
        }
        if instructions:
            payload["instructions"] = instructions
        if json_schema is not None:
            payload["text"] = {"format": {"type": "json_schema", "name": "result", "schema": json_schema}}
        elif json_mode:
            payload["text"] = {"format": {"type": "json_object"}}
        return url, headers, payload

    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_schema is not None:
        payload["response_format"] = {"type": "json_schema", "json_schema": json_schema}
    elif json_mode:
        payload["response_format"] = {"type": "json_object"}
    return url, headers, payload


class ChatResult(BaseModel):
    content: str = ""
    finish: str | None = None
    model: str | None = None
    total_tokens: int | None = None


def parse_response(api_format: str, data: Any) -> ChatResult:
    """Normalize a provider response to (content, finish, model, tokens)."""
    if not isinstance(data, dict):
        return ChatResult(content="")

    # 旧版兼容：非 OpenAI 结构但含 answer 字段
    if "answer" in data and not data.get("choices") and not data.get("content") and not data.get("output"):
        return ChatResult(content=str(data["answer"]))

    fmt = normalize_format(api_format)

    if fmt == "anthropic":
        blocks = data.get("content") or []
        text = "".join(
            str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        stop = data.get("stop_reason")
        usage = data.get("usage") or {}
        total = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0) if usage else None
        return ChatResult(
            content=text,
            finish="length" if stop == "max_tokens" else stop,
            model=data.get("model"),
            total_tokens=total,
        )

    if fmt == "responses":
        status = data.get("status")
        details = data.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        usage = data.get("usage") or {}
        return ChatResult(
            content=_responses_text(data),
            finish="length" if (status == "incomplete" and reason == "max_output_tokens") else status or "stop",
            model=data.get("model"),
            total_tokens=usage.get("total_tokens") if isinstance(usage, dict) else None,
        )

    choices = data.get("choices") or []
    if choices:
        choice = choices[0] if isinstance(choices[0], dict) else {}
        usage = data.get("usage") or {}
        return ChatResult(
            content=(choice.get("message") or {}).get("content") or "",
            finish=choice.get("finish_reason"),
            model=data.get("model"),
            total_tokens=usage.get("total_tokens") if isinstance(usage, dict) else None,
        )
    return ChatResult(content="")


def _responses_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    parts: list[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") not in (None, "message"):
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("type") in ("output_text", "text") and block.get("text"):
                parts.append(str(block["text"]))
    return "".join(parts)


# ── 连通性 / 模型列表探测 ──


def probe_models(endpoint: LLMEndpoint, timeout: float = 15.0) -> list[str]:
    resp = httpx.get(models_endpoint(endpoint), headers=auth_headers(endpoint), timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    items = data.get("data") if isinstance(data, dict) else data
    models: list[str] = []
    for item in items or []:
        name = str((item.get("id") if isinstance(item, dict) else item) or "").strip()
        if name and name not in models:
            models.append(name)
    return models


def test_model(endpoint: LLMEndpoint, model: str, timeout: float = 60.0) -> ChatResult:
    messages = [{"role": "user", "content": '回复 JSON：{"ok": true}'}]
    url, headers, payload = build_request(
        endpoint, model, messages, temperature=0.0, max_tokens=64
    )
    resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    return parse_response(endpoint.api_format, resp.json())
