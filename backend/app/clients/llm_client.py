"""OpenAI-compatible LLM client with layered error handling.

Error taxonomy (callers branch on these):
- LLMTransientError  : network/rate-limit failures that MAY succeed on retry
                       (timeouts, connect errors, 429, 5xx). Retried at the
                       transport layer only.
- LLMProviderError   : deterministic provider rejections (4xx: bad model,
                       auth, context length). Never retried.
- LLMOutputError     : the transport succeeded but the payload is unusable
                       (empty content, truncation, malformed JSON). Repair
                       models handle these, not network retries.

The client reuses one process-wide httpx.AsyncClient (keep-alive connection
pool); split timeouts keep slow model generation from hanging connects.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from typing import Any, AsyncIterator

import httpx
from app.core.config import Settings
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")


class LLMTransientError(ValueError):
    """Network/rate-limit failure; retrying the same request may succeed."""


class LLMProviderError(ValueError):
    """Deterministic provider rejection; retrying will not help."""


class LLMOutputError(ValueError):
    """Transport succeeded but the response payload is unusable."""


class LLMTruncationError(LLMOutputError):
    """finish_reason=length: the output budget was too small for this prompt.

    Retrying the same request (even with the repair model) reproduces the
    truncation — the fix is a smaller scope or a bigger budget, so callers
    should split the work (field groups, entity batches) or raise max_tokens.
    """


_shared_client: httpx.AsyncClient | None = None
_shared_client_lock: asyncio.Lock | None = None


def _client_lock() -> asyncio.Lock:
    global _shared_client_lock
    if _shared_client_lock is None:
        _shared_client_lock = asyncio.Lock()
    return _shared_client_lock


class LLMClient:
    """OpenAI-compatible client for document extraction."""

    def __init__(self, settings: Settings, sys_config: SysConfigService | None = None):
        self.settings = settings
        self.sys_config = sys_config

    def _get_config(self, key: str, default: str | None = None) -> str:
        if self.sys_config:
            val = self.sys_config.get_config(key)
            if val:
                return val
        return getattr(self.settings, key, default)

    def api_url(self) -> str:
        url = str(self._get_config("llm_api_url", "") or "").strip()
        if not url:
            raise ValueError("未配置 LLM API（llm_api_url）")
        return url

    def model_for(self) -> str:
        model = str(self._get_config("llm_model", "") or "").strip()
        if not model:
            raise ValueError("未配置主抽取模型（llm_model）")
        return model

    def repair_model(self) -> str:
        """Return the optional repair model, falling back to the primary."""
        return str(self._get_config("llm_repair_model", "") or "").strip() or self.model_for()

    def light_model(self) -> str | None:
        """Optional light model for enhancement passes (heading structure
        review, field query expansion). None disables those passes; the
        extraction main path never uses this model."""
        model = str(self._get_config("llm_model_light", "") or "").strip()
        return model or None

    # ── shared transport ──

    async def _client(self) -> httpx.AsyncClient:
        """Process-wide AsyncClient with keep-alive and split timeouts."""
        global _shared_client
        if _shared_client is None:
            async with _client_lock():
                if _shared_client is None:
                    timeout = httpx.Timeout(
                        connect=self.settings.llm_connect_timeout_seconds,
                        pool=self.settings.llm_pool_timeout_seconds,
                        write=self.settings.llm_write_timeout_seconds,
                        read=self.settings.llm_read_timeout_seconds,
                    )
                    _shared_client = httpx.AsyncClient(
                        timeout=timeout,
                        limits=httpx.Limits(
                            max_connections=50,
                            max_keepalive_connections=10,
                        ),
                    )
        return _shared_client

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
        allow_partial: bool = False,
    ) -> str:
        """Chat with the LLM and return assistant content.

        Network-level retries only (transient errors); provider rejections and
        output problems surface as typed exceptions for the caller to handle
        (repair model etc). With allow_partial=True a truncated (finish=length)
        response returns its partial content instead of raising, so callers
        that can salvage prefixes (graph identification) do not lose it.
        """
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        payload: dict[str, Any] = {
            "model": model or self.model_for(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        # Disable reasoning for models that support the `thinking` field when
        # LLM_DISABLE_THINKING=true. This covers both Doubao Seed 2.x and
        # DeepSeek V4: with reasoning enabled, long extraction prompts (10k
        # char evidence) can take 10+ minutes per call; disabled they finish
        # in seconds. Ark-code (the coding endpoint's flagship) also supports
        # it and burns most of the output budget on reasoning otherwise —
        # leaving the heading-review JSON truncated (finish_reason=length).
        # Unsupported models simply ignore the field.
        model_name = (model or self.model_for()).lower()
        if self.settings.llm_disable_thinking and (
            "seed-2" in model_name or "deepseek" in model_name or "ark-code" in model_name
        ):
            payload["thinking"] = {"type": "disabled"}
        if json_schema is not None:
            payload["response_format"] = {"type": "json_schema", "json_schema": json_schema}
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = self._headers()
        client = await self._client()
        request_id = uuid.uuid4().hex[:10]
        prompt_chars = len(user) + len(system)
        retries = max(0, self.settings.llm_network_retries)

        response: httpx.Response | None = None
        for attempt in range(retries + 1):
            started = time.perf_counter()
            try:
                response = await client.post(self.api_url(), json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                if attempt < retries:
                    await self._backoff(attempt)
                    continue
                raise LLMTransientError(
                    f"LLM request timed out ({type(exc).__name__}) after {attempt + 1} attempts"
                ) from exc
            except httpx.NetworkError as exc:
                if attempt < retries:
                    logger.warning(
                        "llm network fail request_id=%s attempt=%s/%s error=%s",
                        request_id, attempt + 1, retries + 1, type(exc).__name__,
                    )
                    await self._backoff(attempt)
                    continue
                raise LLMTransientError(
                    f"LLM API request failed ({type(exc).__name__}): {exc}"
                ) from exc

            provider_ms = int((time.perf_counter() - started) * 1000)

            if response.status_code == 429:
                retry_after = self._retry_after(response) or (2 ** attempt)
                if attempt < retries:
                    logger.warning(
                        "llm rate-limited request_id=%s attempt=%s/%s retry_after=%ss",
                        request_id, attempt + 1, retries + 1, retry_after,
                    )
                    await asyncio.sleep(retry_after)
                    continue
                raise LLMTransientError(
                    f"LLM rate limited (429) after {attempt + 1} attempts"
                )
            if response.status_code >= 500:
                if attempt < retries:
                    logger.warning(
                        "llm 5xx request_id=%s attempt=%s/%s status=%s",
                        request_id, attempt + 1, retries + 1, response.status_code,
                    )
                    await self._backoff(attempt)
                    continue
                raise LLMTransientError(
                    f"LLM API error {response.status_code} after {attempt + 1} attempts: {response.text[:300]}"
                )
            if response.status_code >= 400:
                raise LLMProviderError(
                    f"LLM API error {response.status_code}: {response.text[:500]}"
                )
            break

        if response is None:
            raise LLMTransientError("LLM request failed without response")

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"LLM response is not JSON: {exc}") from exc

        content = self._extract_content(data, max_tokens, request_id, prompt_chars, provider_ms, model, allow_partial=allow_partial)
        return content

    def _extract_content(
        self,
        data: dict[str, Any],
        max_tokens: int,
        request_id: str,
        prompt_chars: int,
        provider_ms: int,
        requested_model: str | None,
        allow_partial: bool = False,
    ) -> str:
        """Normalize the assistant content and emit one rich log line."""
        if "choices" in data and data["choices"]:
            choice = data["choices"][0]
            message = choice.get("message") or {}
            content = message.get("content") or ""
            finish = choice.get("finish_reason")
            usage = data.get("usage") or {}
            logger.info(
                "llm request_id=%s model=%s requested=%s attempts=%s provider_ms=%s "
                "prompt_chars=%s tokens=%s finish=%s",
                request_id,
                data.get("model"),
                requested_model or self.model_for(),
                1,  # transport attempts are logged per-attempt above
                provider_ms,
                prompt_chars,
                usage.get("total_tokens"),
                finish,
            )
            if finish == "length":
                logger.warning(
                    "llm truncated request_id=%s model=%s max_tokens=%s",
                    request_id, data.get("model"), max_tokens,
                )
                if allow_partial and content:
                    logger.info("llm truncated content returned as partial request_id=%s", request_id)
                    return content
                raise LLMTruncationError(
                    "LLM 输出被截断（finish_reason=length）：请减小单次抽取范围或提高输出预算"
                )
            if not content:
                raise LLMOutputError(
                    "LLM returned empty content (model=%s, finish=%s)"
                    % (data.get("model"), finish)
                )
            return content
        if "answer" in data:
            return data["answer"]
        raise LLMOutputError("LLM API response must be OpenAI-compatible or include `answer`.")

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
            "model": model or self.model_for(),
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        headers = self._headers()
        client = await self._client()
        async with client.stream("POST", self.api_url(), json=payload, headers=headers) as response:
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

    async def _backoff(self, attempt: int) -> None:
        """Exponential backoff with random jitter (1s, 2s, 4s ...)."""
        delay = (2 ** attempt) + random.uniform(0, 0.5)
        await asyncio.sleep(delay)

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if not raw:
            return None
        try:
            return max(0.0, float(raw))
        except ValueError:
            return None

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
