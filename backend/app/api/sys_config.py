import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.db.database import get_db
from app.db.oracle import ORACLE_KEYS, config_from_mapping, connect as oracle_connect
from app.services.llm_endpoint_service import (
    LLMEndpoint,
    api_format_options,
    build_endpoint,
    normalize_format,
    probe_models,
    test_model,
)
from app.services.sys_config_service import SysConfigService

router = APIRouter(prefix="/sys_configs", tags=["sys_configs"])

def get_sys_config_service() -> SysConfigService:
    return SysConfigService(get_db())

class SysConfigSave(BaseModel):
    configs: dict[str, str]

class UiConfigSave(BaseModel):
    """界面偏好开关（布尔值统一存 'true'/'false' 到 sys_configs）。"""
    enabled: bool

class LLMConnection(BaseModel):
    """页面上的单份通用 LLM 连接配置（可未保存直接用于探测/测试）。"""
    llm_api_url: str = ""
    llm_api_key: str = ""
    llm_api_format: str = "openai"

    def endpoint(self) -> LLMEndpoint:
        return LLMEndpoint(
            base_url=self.llm_api_url.strip(),
            api_key=self.llm_api_key.strip(),
            api_format=normalize_format(self.llm_api_format),
        )

class LLMTestRequest(LLMConnection):
    model: str = ""

from app.core.config import get_settings

# 抽取策略 / 质量门禁等仍以 sys_configs 覆盖 env 的方式生效。
_LLM_KEYS = [
    "llm_api_url",
    "llm_api_key",
    "llm_api_format",
    "llm_model",
    "llm_model_light",
    "llm_thinking_disabled_models",
    "llm_min_evidence_coverage",
    "llm_min_quality_score",
    "llm_entity_identify_mode",
    "llm_extract_max_tokens",
    "llm_retrieval_group_fields",
    # 速率与输出模式(直接决定调用次数/单次体积/严格模式开销)
    "llm_json_schema",
    "llm_disable_thinking",
    "llm_max_input_chars",
    "llm_extract_max_concurrency",
    "llm_extract_overlap",
    # Graph recall & quality gates (graph pipeline only)
    "graph_section_candidate_limit",
    "graph_candidate_budget",
    "graph_min_evidence_coverage",
    "graph_min_node_quality",
    "graph_reject_node_quality",
    "graph_min_relation_quality",
    "graph_purge_low_score",
    "graph_purge_orphan_jobs",
    "graph_relation_candidates_enabled",
    "graph_relation_candidate_max",
    "graph_relation_verify_batch",
    "graph_basis_candidate_quota",
    "graph_identify_strategy",
    "graph_identify_judge_batch",
    "graph_semantic_model",
    "graph_claim_review_model",
    "graph_semantic_max_concurrency",
    "graph_semantic_bundle_chars",
]


@router.get("/llm")
def get_llm_configs(service: SysConfigService = Depends(get_sys_config_service)):
    """Get LLM connection + extraction configs."""
    all_configs = service.get_all_configs()
    settings = get_settings()

    configs = {k: str(all_configs.get(k, "")) for k in _LLM_KEYS}

    def _effective(key: str) -> str:
        page_value = all_configs.get(key, "")
        if page_value != "":
            return str(page_value)
        # `or ""` 会把 False / 0 显示成空串,导致前端占位提示与真实生效值相反
        env_value = getattr(settings, key, "")
        return "" if env_value is None else str(env_value)

    effective = {k: _effective(k) for k in _LLM_KEYS}

    return {
        "configs": configs,
        "effective": effective,
        "api_formats": api_format_options(),
    }

@router.put("/llm")
def save_llm_configs(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save/update LLM connection + extraction configs."""
    service.save_configs_batch(payload.configs)
    return {"success": True, "saved_keys": list(payload.configs.keys())}


@router.post("/llm/models")
def list_llm_models(payload: LLMConnection):
    """Probe `<Base URL>/models` for the configured endpoint.

    Failures are reported via success=false (never a 500) so the page can show
    the provider's error verbatim.
    """
    endpoint = payload.endpoint()
    if not endpoint.base_url:
        return {"success": False, "message": "请先填写 Base URL"}
    try:
        models = probe_models(endpoint)
    except httpx.HTTPStatusError as exc:
        return {"success": False, "message": f"模型列表请求失败：HTTP {exc.response.status_code} {exc.response.text[:200]}"}
    except Exception as exc:
        return {"success": False, "message": f"模型列表请求失败：{type(exc).__name__}: {exc}"}
    if not models:
        return {"success": False, "message": "供应商返回了空的模型列表"}
    return {"success": True, "models": models}


@router.post("/llm/test")
def test_llm_connection(payload: LLMTestRequest):
    """Live-verify the endpoint with one minimal chat request."""
    endpoint = payload.endpoint()
    if not endpoint.base_url:
        return {"success": False, "message": "请先填写 Base URL"}
    model = payload.model.strip()
    if not model:
        return {"success": False, "message": "请先填写或选择模型"}
    resolved = build_endpoint(endpoint)
    started = time.perf_counter()
    try:
        result = test_model(endpoint, model)
    except httpx.HTTPStatusError as exc:
        return {
            "success": False,
            "endpoint": resolved,
            "message": f"HTTP {exc.response.status_code}: {exc.response.text[:300]}",
        }
    except httpx.TimeoutException:
        return {"success": False, "endpoint": resolved, "message": "请求超时"}
    except Exception as exc:
        return {"success": False, "endpoint": resolved, "message": f"{type(exc).__name__}: {exc}"}
    return {
        "success": True,
        "message": "连接成功",
        "model": model,
        "api_format": endpoint.api_format,
        "endpoint": resolved,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "reply": (result.content or "")[:200],
    }


# 界面偏好开关：系统设置页控制悬浮球等全局 UI 的显隐。
# 默认关闭（开关打开才出现）；值以 'true'/'false' 落 sys_configs。
_UI_BOOL_KEYS = {"ai_assistant_enabled": False}


def _as_bool(value: Any, default: bool = False) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on") if value not in (None, "") else default


@router.get("/ui")
def get_ui_configs(service: SysConfigService = Depends(get_sys_config_service)):
    """Get UI preference toggles (e.g. AI assistant floating ball)."""
    all_configs = service.get_all_configs()
    return {
        key: _as_bool(all_configs.get(key), default)
        for key, default in _UI_BOOL_KEYS.items()
    }


@router.put("/ui")
def save_ui_configs(payload: UiConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save the AI assistant visibility toggle. Restricted to the UI whitelist."""
    service.save_configs_batch({"ai_assistant_enabled": "true" if payload.enabled else "false"})
    return {"success": True, "ai_assistant_enabled": payload.enabled}


@router.get("/database")
def get_database_config(service: SysConfigService = Depends(get_sys_config_service)):
    """Get the page-configured database (Oracle) connection settings."""
    all_configs = service.get_all_configs()
    configs = {key: all_configs.get(key, "") for key in ORACLE_KEYS}
    return {"configs": configs}


@router.put("/database")
def save_database_config(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Save/update the database (Oracle) connection settings from the UI page."""
    configs = {key: value for key, value in payload.configs.items() if key in ORACLE_KEYS}
    service.save_configs_batch(configs)
    return {"success": True, "saved_keys": list(configs.keys())}


@router.post("/database/test")
def test_database_config(payload: SysConfigSave, service: SysConfigService = Depends(get_sys_config_service)):
    """Test the Oracle connection.

    Merges the form values (payload) over the currently saved settings, so the
    page can verify an in-progress edit without saving it first.
    """
    merged = {**service.get_all_configs(), **payload.configs}
    config = config_from_mapping(merged)
    if not config.is_complete:
        return {"success": False, "message": "连接参数不完整：需要 主机 / 端口 / 服务名 / 用户名"}
    try:
        with oracle_connect(config) as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM DUAL")
            cur.fetchone()
        return {"success": True, "message": f"连接成功（{config.dsn}）"}
    except Exception as exc:
        return {"success": False, "message": f"连接失败: {exc}"}
