from typing import Any

from app.db.database import Database, utc_now


def resolve_config(settings: Any, sys_config: "SysConfigService | None", key: str, default: Any = None) -> Any:
    """页面配置优先、其次 env/默认值的统一取值入口。

    凡是设置页暴露的键,读取点都必须经过这里,否则用户保存后不会生效
    (页面写入的是 sys_configs 表,而直接 `settings.<key>` 只读 env)。
    返回类型由 Settings 上同名字段的类型决定,便于调用方直接当 int/bool/float 用。
    """
    fallback = getattr(settings, key, default)
    if sys_config is not None:
        val = sys_config.get_config(key)
        if val is not None and str(val).strip() != "":
            # 类型由 Settings 同名字段决定;非法值回退 env,避免把 "abc" 当数字传下去。
            if isinstance(fallback, bool):
                text = str(val).strip().lower()
                if text in ("true", "1", "yes", "on"):
                    return True
                if text in ("false", "0", "no", "off"):
                    return False
                return fallback
            if isinstance(fallback, (int, float)):
                try:
                    return type(fallback)(val)
                except (TypeError, ValueError):
                    return fallback
            return val
    return fallback


class SysConfigService:
    def __init__(self, db: Database):
        self.db = db

    def get_all_configs(self) -> dict[str, str]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT key, value FROM sys_configs").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def get_config(self, key: str, default: str = "") -> str:
        with self.db.connect() as conn:
            row = conn.execute("SELECT value FROM sys_configs WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def save_configs_batch(self, configs: dict[str, str]) -> None:
        now = utc_now()
        with self.db.connect() as conn:
            for key, value in configs.items():
                conn.execute(
                    "INSERT INTO sys_configs(key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = ?, updated_at = ?",
                    (key, value, now, value, now),
                )
