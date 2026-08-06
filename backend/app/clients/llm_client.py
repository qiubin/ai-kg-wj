from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import httpx
from app.core.config import Settings
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")


class LLMClient:
    """Multi-model LLM adapter for knowledge extraction.

    Supports model routing by task type (extract/light).
    """

    def __init__(self, settings: Settings, sys_config: SysConfigService | None = None):
        self.settings = settings
        self.sys_config = sys_config

    def _get_config(self, key: str, default: str | None = None) -> str:
        if self.sys_config:
            val = self.sys_config.get_config(key)
            if val:
                return val
        return getattr(self.settings, key, default)

    # ── routing helpers ──

    def _model_for(self, task: str) -> str:
        router_enabled = self.settings.llm_router_enabled
        if not router_enabled:
            return self._get_config("llm_model")
            
        # Try dynamic mapping first
        if self.sys_config:
            mapped = self.sys_config.get_config(f"llm_model_{task}")
            if mapped:
                return mapped
                
        return self.settings.resolve_model(task)

    # ── cloud chat ──

    async def _chat(
        self,
        user: str,
        system: str = "",
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        json_mode: bool = False,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        """Chat with the LLM and return assistant content.

        `json_mode=True` requests `response_format: {"type": "json_object"}`.
        If `json_schema` is provided it takes precedence and requests
        `response_format: {"type": "json_schema", "json_schema": ...}` (strict
        structured output). The prompt must mention "json".
        """
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        payload: dict[str, Any] = {
            "model": model or self._get_config("llm_model"),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_schema is not None:
            payload["response_format"] = {"type": "json_schema", "json_schema": json_schema}
        elif json_mode:
            # Request guaranteed-valid JSON. The prompt must mention "json".
            payload["response_format"] = {"type": "json_object"}

        headers = self._headers()
        async with httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client:
            try:
                llm_api_url = self._get_config("llm_api_url")
                response = await client.post(llm_api_url, json=payload, headers=headers)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # Keep the provider's error body (model not found / rate limit / context
                # length ...) so callers can diagnose instead of a bare 500.
                raise ValueError(f"LLM API error {response.status_code}: {response.text}") from exc
            except httpx.HTTPError as exc:
                raise ValueError(f"LLM API request failed: {exc}") from exc
            data = response.json()

        if "choices" in data and data["choices"]:
            choice = data["choices"][0]
            message = choice.get("message") or {}
            content = message.get("content") or ""
            finish = choice.get("finish_reason")

            if finish == "length":
                logger.warning(
                    "LLM output truncated (finish_reason=length, model=%s, max_tokens=%s); content may be incomplete",
                    data.get("model"), max_tokens,
                )
            if not content:
                raise ValueError(
                    "LLM returned empty content (model=%s, finish=%s). For reasoning models, raise max_tokens."
                    % (data.get("model"), finish)
                )
            logger.info(
                "llm model=%s requested=%s tokens=%s finish=%s",
                data.get("model"), model or self._get_config("llm_model"),
                (data.get("usage") or {}).get("total_tokens"), finish,
            )
            return content
        if "answer" in data:
            return data["answer"]
        raise ValueError("LLM API response must be OpenAI-compatible or include `answer`.")

    async def _chat_stream(
        self,
        user: str,
        system: str = "",
        model: str | None = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        payload: dict[str, Any] = {
            "model": model or self._get_config("llm_model"),
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        headers = self._headers()
        async with httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client:
            llm_api_url = self._get_config("llm_api_url")
            async with client.stream("POST", llm_api_url, json=payload, headers=headers) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data_str = line[len("data:"):].strip()
                        if data_str == "[DONE]":
                            return
                        try:
                            data = json.loads(data_str)
                            delta = data.get("choices", [{}])[0].get("delta", {})
                            content = delta.get("content", "")
                            if content:
                                yield content
                        except json.JSONDecodeError:
                            continue

    # ── helpers ──

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        llm_api_key = self._get_config("llm_api_key")
        if llm_api_key:
            headers["Authorization"] = f"Bearer {llm_api_key}"
        return headers

    @staticmethod
    def _extract_json_array(text: str) -> str:
        """Extract a JSON array from potentially noisy LLM output."""
        text = text.strip()
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            return text[start : end + 1]
        return "[]"

    @staticmethod
    def _extract_json(text: str) -> str:
        """Extract a JSON object or array from potentially noisy LLM output."""
        text = text.strip()
        start_obj = text.find("{")
        start_arr = text.find("[")
        end_obj = text.rfind("}")
        end_arr = text.rfind("]")

        starts = [s for s in (start_obj, start_arr) if s != -1]
        ends = [e for e in (end_obj, end_arr) if e != -1]

        if not starts or not ends:
            return text

        start = min(starts)
        end = max(ends)

        if end > start:
            candidate = text[start : end + 1]
            # Defensive: strip one redundant outer brace pair (e.g. `{{...}}`)
            # without touching the inner payload. The data itself still comes
            # from the model; this only normalises envelope formatting.
            if candidate.startswith("{{{") and candidate.endswith("}}}}"):
                candidate = candidate[1:-1]
            elif candidate.startswith("{{") and candidate.endswith("}}"):
                candidate = candidate[1:-1]
            return candidate
        return text
