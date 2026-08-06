from typing import Any

from app.db.database import Database, utc_now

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
