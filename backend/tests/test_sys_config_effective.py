"""设置页「保存后是否真的生效」的静态不变式。

设置页把值写进 sys_configs 表,后端只有通过 resolve_config / _get_config
(页面优先、其次 env)读取才会生效。直接读 `settings.<key>` 只认 env,
于是该字段在页面上可改、保存成功、却毫无作用 —— 这类"死开关"已经出现过
(llm_extract_max_tokens)。本测试遍历 _LLM_KEYS,确保每个键都有覆盖式读取点。
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from app.api.sys_config import _LLM_KEYS

APP_DIR = Path(__file__).resolve().parent.parent / "app"

def _overlay_pattern(key: str) -> re.Pattern[str]:
    """覆盖式读取:_get_config("<key>") 或 resolve_config(..., "<key>", ...)。"""
    return re.compile(r"(?:_get_config|resolve_config)\([^\n]*['\"]" + re.escape(key) + r"['\"]")


def _sources() -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in APP_DIR.rglob("*.py") if "__pycache__" not in str(p)}


def test_every_exposed_key_is_read_through_overlay() -> None:
    sources = _sources()
    dead: list[str] = []
    for key in _LLM_KEYS:
        pattern = _overlay_pattern(key)
        if not any(pattern.search(text) for text in sources.values()):
            dead.append(key)
    assert not dead, (
        "以下键在设置页可编辑,但没有任何覆盖式读取点(resolve_config / _get_config),"
        f"保存后不会生效:{dead}"
    )


def test_no_exposed_key_is_read_from_settings_directly() -> None:
    """页面暴露的键不得直接读 settings.<key>(那等于绕开页面配置)。"""
    sources = _sources()
    offenders: list[str] = []
    for key in _LLM_KEYS:
        pattern = re.compile(r"settings\." + key + r"\b")
        for path, text in sources.items():
            if pattern.search(text):
                offenders.append(f"{path.relative_to(APP_DIR.parent)}: {key}")
    assert not offenders, f"以下键绕过了页面配置,直接读 env: {offenders}"


def test_resolve_config_prefers_page_over_env() -> None:
    """resolve_config:页面有值则用页面值,并保持 Settings 字段的类型。"""
    from app.services.sys_config_service import resolve_config

    class _Settings:
        llm_extract_max_tokens = 4096
        llm_json_schema = False
        llm_min_evidence_coverage = 0.6

    class _SysConfig:
        def __init__(self, values: dict[str, str]):
            self.values = values

        def get_config(self, key: str, default: str = "") -> str:
            return self.values.get(key, default)

    override = resolve_config(_Settings(), _SysConfig({"llm_extract_max_tokens": "8192"}), "llm_extract_max_tokens")
    assert override == 8192 and isinstance(override, int)

    fallback = resolve_config(_Settings(), _SysConfig({}), "llm_extract_max_tokens")
    assert fallback == 4096

    # 布尔按语义解析,不能把 "false" 当成真值
    assert resolve_config(_Settings(), _SysConfig({"llm_json_schema": "true"}), "llm_json_schema") is True
    assert resolve_config(_Settings(), _SysConfig({"llm_json_schema": "false"}), "llm_json_schema") is False

    # 浮点
    assert resolve_config(_Settings(), _SysConfig({"llm_min_evidence_coverage": "0.75"}), "llm_min_evidence_coverage") == 0.75

    # 非法值或空值回退 env 默认
    assert resolve_config(_Settings(), _SysConfig({"llm_extract_max_tokens": "abc"}), "llm_extract_max_tokens") == 4096
    assert resolve_config(_Settings(), _SysConfig({"llm_extract_max_tokens": "   "}), "llm_extract_max_tokens") == 4096

    # 无 sys_config 时等价于直接读 settings
    assert resolve_config(_Settings(), None, "llm_extract_max_tokens") == 4096


def test_ai_assistant_ui_toggle_http_roundtrip() -> None:
    """AI 助手开关：默认关闭，保存后 GET 立刻反映，且只动白名单键。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.sys_config import get_sys_config_service, router
    from app.db.database import Database
    from app.services.sys_config_service import SysConfigService

    with tempfile.TemporaryDirectory() as directory:
        db = Database(Path(directory) / "ui.db")
        service = SysConfigService(db)
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_sys_config_service] = lambda: service
        with TestClient(app) as client:
            before = client.get("/api/sys_configs/ui")
            assert before.status_code == 200
            assert before.json()["ai_assistant_enabled"] is False

            saved = client.put("/api/sys_configs/ui", json={"enabled": True})
            assert saved.status_code == 200
            assert saved.json() == {"success": True, "ai_assistant_enabled": True}
            assert client.get("/api/sys_configs/ui").json()["ai_assistant_enabled"] is True

            client.put("/api/sys_configs/ui", json={"enabled": False})
            assert client.get("/api/sys_configs/ui").json()["ai_assistant_enabled"] is False

