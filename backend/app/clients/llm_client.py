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
import ipaddress
import json
import logging
import random
import time
import urllib.parse
import uuid
from typing import Any, AsyncGenerator

import httpx
from app.core.config import Settings
from app.services.llm_endpoint_service import (
    DEFAULT_FORMAT,
    ChatResult,
    LLMEndpoint,
    build_endpoint,
    build_request,
    normalize_format,
    parse_response,
)
from app.services.sys_config_service import SysConfigService, resolve_config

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
_shared_client_trust: bool | None = None
_shared_client_lock: asyncio.Lock | None = None


def _client_trust_env(base_url: str) -> bool:
    """是否让 httpx 采用系统/环境代理(trust_env)。

    局域网与本机地址必须 **False**:用户机器上的 VPN/Clash/公司代理会把发往内网网关
    的请求劫持出去,表现为 `ConnectError: All connection attempts failed` 或网关 502,
    而直连其实是通的。公网地址(域名/公网 IP)保留代理能力,方便需要出网代理的环境。
    """
    try:
        host = urllib.parse.urlsplit(base_url or "").hostname or ""
    except ValueError:
        return True
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        return not ipaddress.ip_address(host).is_private
    except ValueError:
        return True  # 域名:可能是公网服务,保留环境代理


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

    def endpoint(self) -> LLMEndpoint:
        """Effective connection (Base URL / API 格式 / Key)：页面配置优先，其次 env。"""
        return LLMEndpoint(
            base_url=str(self._get_config("llm_api_url", "") or "").strip(),
            api_key=str(self._get_config("llm_api_key", "") or "").strip(),
            api_format=normalize_format(self._get_config("llm_api_format", DEFAULT_FORMAT)),
        )

    def api_url(self) -> str:
        """Effective request endpoint (also used as an 'is the LLM configured?'
        probe by callers)."""
        endpoint = self.endpoint()
        if not endpoint.base_url:
            raise ValueError("未配置 LLM 服务地址（llm_api_url），请在「系统配置 → 模型配置」填写 Base URL")
        return build_endpoint(endpoint)

    def model_for(self) -> str:
        model = str(self._get_config("llm_model", "") or "").strip()
        if not model:
            raise ValueError("未配置主抽取模型（llm_model）")
        return model

    def light_model(self) -> str | None:
        """Optional light model for enhancement passes (heading structure
        review, field query expansion). None disables those passes; the
        extraction main path never uses this model."""
        model = str(self._get_config("llm_model_light", "") or "").strip()
        return model or None

    def _thinking_disabled(self, model_name: str) -> bool:
        """是否对该模型注入 thinking={"type":"disabled"}。

        关键字表来自 llm_thinking_disabled_models（页面可改），子串匹配、
        大小写不敏感；未列出的模型不发送该字段。
        """
        if not resolve_config(self.settings, self.sys_config, "llm_disable_thinking", True):
            return False
        hints = str(self._get_config("llm_thinking_disabled_models", "") or "")
        lowered = model_name.lower()
        return any(hint.strip().lower() in lowered for hint in hints.split(",") if hint.strip())

    # ── shared transport ──

    async def _client(self) -> httpx.AsyncClient:
        """Process-wide AsyncClient with keep-alive and split timeouts.

        `trust_env` 由网关地址决定:局域网/本机地址置 False,避免系统代理(VPN/Clash/
        公司代理)把内网请求劫持走 —— 那会表现为 ConnectError 或网关 502;公网地址
        仍尊重环境代理。地址在运行期可能被设置页改掉,故 trust 值变化时重建连接池。
        """
        global _shared_client, _shared_client_trust
        trust = _client_trust_env(self._get_config("llm_api_url", "") or "")
        if _shared_client is not None and _shared_client_trust != trust:
            async with _client_lock():
                if _shared_client is not None and _shared_client_trust != trust:
                    await _shared_client.aclose()
                    _shared_client = None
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
                        trust_env=trust,
                        limits=httpx.Limits(
                            max_connections=50,
                            max_keepalive_connections=10,
                        ),
                    )
                    _shared_client_trust = trust
                    logger.info("llm transport ready trust_env=%s (网关代理策略)", trust)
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

        endpoint = self.endpoint()
        model_name = model or self.model_for()
        url, headers, payload = build_request(
            endpoint,
            model_name,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            json_schema=json_schema,
        )
        # 思考型模型在抽取长提示时会先烧掉大量输出预算再回答，导致 JSON 被截断
        # （finish_reason=length）且单次调用耗时上百秒；命中关键字时禁用思考。
        # 仅 openai 协议携带该字段（见 llm_thinking_disabled_models 的说明）。
        thinking_injected = (
            normalize_format(endpoint.api_format) == "openai" and self._thinking_disabled(model_name)
        )
        if thinking_injected:
            payload["thinking"] = {"type": "disabled"}

        client = await self._client()
        request_id = uuid.uuid4().hex[:10]
        prompt_chars = len(user) + len(system)
        retries = max(0, self.settings.llm_network_retries)

        # 关键字表是猜测：供应商若不认识 `thinking` 会以 4xx 拒绝，此时去掉该字段
        # 按默认行为重试一次，避免把「兼容性优化」变成硬失败。
        # 同理：不少网关不支持 response_format=json_schema（实测本项目网关返回
        # "This response_format type is unavailable now"），此时降级为 json_object 重试一次，
        # 而不是让整篇抽取直接失败（结构合规性仍由本地 SchemaValidator 校验）。
        schema_downgraded = False
        while True:
            response, provider_ms = await self._post_with_retries(
                client, url, headers, payload, request_id, retries
            )
            if response.status_code < 400:
                break
            if thinking_injected:
                logger.warning(
                    "llm provider rejected `thinking` request_id=%s status=%s; retrying without it",
                    request_id, response.status_code,
                )
                payload.pop("thinking", None)
                thinking_injected = False
                continue
            if json_schema is not None and not schema_downgraded:
                logger.warning(
                    "llm provider rejected strict json_schema request_id=%s status=%s; "
                    "retrying with json_object: %s",
                    request_id, response.status_code, response.text[:200],
                )
                payload["response_format"] = {"type": "json_object"}
                schema_downgraded = True
                continue
            raise LLMProviderError(
                f"LLM API error {response.status_code}: {response.text[:500]}"
            )

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"LLM response is not JSON: {exc}") from exc

        result = parse_response(endpoint.api_format, data)
        return self._finalize_result(
            result, max_tokens, request_id, prompt_chars, provider_ms, model_name, allow_partial=allow_partial
        )

    async def chat_json(
        self,
        user: str,
        system: str = "",
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> Any:
        """公开包装：JSON 模式对话并解析为 Python 对象（内部复用 _chat/_extract_json）。

        回归背景：规则起草等服务曾直接调 self.llm._chat 私有方法，破坏封装；
        统一走此公开入口。
        """
        text = await self._chat(
            user,
            system=system,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
        )
        return json.loads(self._extract_json(text))

    async def _chat_messages(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> str:
        """Non-streaming multi-turn chat (assistant fallback path)."""
        endpoint = self.endpoint()
        model_name = self.model_for()
        url, headers, payload = build_request(
            endpoint, model_name, messages,
            temperature=temperature, max_tokens=max_tokens,
        )
        client = await self._client()
        request_id = uuid.uuid4().hex[:10]
        retries = max(0, self.settings.llm_network_retries)
        response, _provider_ms = await self._post_with_retries(
            client, url, headers, payload, request_id, retries
        )
        if response.status_code >= 400:
            raise LLMProviderError(
                f"LLM API error {response.status_code}: {response.text[:500]}"
            )
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"LLM response is not JSON: {exc}") from exc
        return parse_response(endpoint.api_format, data).content

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncGenerator[str, None]:
        """Yield assistant text deltas for the AI assistant chat.

        openai / anthropic 协议走 SSE 流式；responses 协议（事件流结构
        因供应商而异）降级为单次非流式，一次 yield 全文——前端无感。
        抽取主路径（_chat）不受影响。
        """
        endpoint = self.endpoint()
        if normalize_format(endpoint.api_format) == "responses":
            yield await self._chat_messages(messages, temperature, max_tokens)
            return
        model_name = self.model_for()
        url, headers, payload = build_request(
            endpoint, model_name, messages,
            temperature=temperature, max_tokens=max_tokens,
        )
        payload["stream"] = True
        client = await self._client()
        request_id = uuid.uuid4().hex[:10]
        logger.info("llm stream chat start request_id=%s model=%s", request_id, model_name)
        async with client.stream("POST", url, headers=headers, json=payload) as response:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", "ignore")
                raise LLMProviderError(
                    f"LLM API error {response.status_code}: {body[:300]}"
                )
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                delta = _stream_delta(endpoint.api_format, chunk)
                if delta:
                    yield delta

    # ── transport ──
    async def _post_with_retries(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        request_id: str,
        retries: int,
    ) -> tuple[httpx.Response, int]:
        """POST with transport retries; raises on exhausted transient failures.

        429/5xx/network errors retry up to `retries` extra attempts (429 honours
        Retry-After). Plain 4xx are returned to the caller for classification.
        Returns (response, provider_ms) where provider_ms is the last attempt's
        provider round-trip time.
        """
        response: httpx.Response | None = None
        provider_ms = 0
        for attempt in range(retries + 1):
            started = time.perf_counter()
            try:
                response = await client.post(url, json=payload, headers=headers)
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
                    # 网关(如 NewAPI)抖动/重启/上游故障常返回 502/503/504,持续几十秒;
                    # 2 次 1s/2s 的重试窗口太短,会让整篇抽取任务直接失败。
                    # 优先尊重网关给的 Retry-After,否则按 2/4/8… 秒退避。
                    delay = self._retry_after(response)
                    logger.warning(
                        "llm 5xx request_id=%s attempt=%s/%s status=%s body=%r delay=%s",
                        request_id, attempt + 1, retries + 1, response.status_code,
                        response.text[:200], delay if delay else f"backoff{attempt + 1}",
                    )
                    if delay:
                        await asyncio.sleep(delay)
                    else:
                        await self._backoff(attempt + 1)
                    continue
                raise LLMTransientError(
                    f"LLM API error {response.status_code} after {attempt + 1} attempts: {response.text[:300]}"
                )
            return response, provider_ms

        raise LLMTransientError("LLM request failed without response")

    def _finalize_result(
        self,
        result: ChatResult,
        max_tokens: int,
        request_id: str,
        prompt_chars: int,
        provider_ms: int,
        requested_model: str | None,
        allow_partial: bool = False,
    ) -> str:
        """Emit one rich log line and enforce the truncation/empty contract."""
        logger.info(
            "llm request_id=%s model=%s requested=%s provider_ms=%s "
            "prompt_chars=%s tokens=%s finish=%s",
            request_id,
            result.model,
            requested_model,
            provider_ms,
            prompt_chars,
            result.total_tokens,
            result.finish,
        )
        if result.finish == "length":
            logger.warning(
                "llm truncated request_id=%s model=%s max_tokens=%s",
                request_id, result.model, max_tokens,
            )
            if allow_partial and result.content:
                logger.info("llm truncated content returned as partial request_id=%s", request_id)
                return result.content
            raise LLMTruncationError(
                "LLM 输出被截断（finish_reason=length）：请减小单次抽取范围或提高输出预算"
            )
        if not result.content:
            raise LLMOutputError(
                "LLM returned empty content (model=%s, finish=%s)"
                % (result.model, result.finish)
            )
        return result.content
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


def _stream_delta(api_format: str, chunk: dict[str, Any]) -> str:
    """Extract the text delta from one SSE chunk (openai / anthropic)."""
    if normalize_format(api_format) == "anthropic":
        if chunk.get("type") == "content_block_delta":
            delta = chunk.get("delta") or {}
            return str(delta.get("text") or "") if delta.get("type") == "text_delta" else ""
        return ""
    choices = chunk.get("choices") or []
    if choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta") or {}
        return str(delta.get("content") or "")
    return ""
