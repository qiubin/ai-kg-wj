"""AI assistant chat — system-wide floating ball backend.

Streaming proxy over the configured model (系统设置 → 模型配置，与抽取同源
LLMClient 注入)。Read-only Q&A: the assistant explains data and reviews
evidence but never mutates anything — data changes keep going through the
explicit review/sync endpoints.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.clients.llm_client import LLMClient
from app.core.config import get_settings
from app.db.database import get_db
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")

router = APIRouter(prefix="/chat", tags=["chat"])

_SYSTEM_PROMPT = (
    "你是医疗知识生产平台（zoe-cdss-knowledge）的 AI 助手，帮医学知识工程师"
    "答疑：图谱模板、字典镜像、抽取出的图谱数据（节点/关系/引句）、依据组合规则等。"
    "回答保持简洁、基于给定上下文；上下文里没有的信息不要编造，明确说不知道。"
    "你可以解释「为什么这个节点没挂上字典码」「这条依据边是否被引句支持」，"
    "但任何数据修改都必须走页面的审核/同步操作，你只做分析建议。"
)


def get_chat_llm() -> LLMClient:
    return LLMClient(get_settings(), SysConfigService(get_db()))


class ChatMessage(BaseModel):
    role: str = "user"
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)
    """页面注入的上下文（当前选中节点/边/引句等），只读。"""
    context: str = ""


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("")
async def chat(payload: ChatRequest, llm: LLMClient = Depends(get_chat_llm)):
    try:
        llm.api_url()
        model = llm.model_for()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{exc}（AI 对话使用与抽取相同的模型配置）") from exc

    messages: list[dict[str, str]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    if payload.context.strip():
        messages.append({
            "role": "system",
            "content": f"当前页面上下文（只读数据，回答时优先依据）：\n{payload.context.strip()[:8000]}",
        })
    # 只保留最近 20 轮，防止上下文无限膨胀。
    messages.extend(m.model_dump() for m in payload.messages[-20:])

    async def stream():
        try:
            async for delta in llm.stream_chat(messages, temperature=0.3, max_tokens=2048):
                yield _sse({"delta": delta})
            yield _sse({"done": True, "model": model})
        except Exception as exc:  # 流中途失败：以 error 帧收尾，前端展示原因
            logger.warning("chat stream failed: %s", str(exc)[:200])
            yield _sse({"error": str(exc)[:300]})

    return StreamingResponse(stream(), media_type="text/event-stream")
