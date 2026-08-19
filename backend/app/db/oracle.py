"""Oracle connection helpers driven by page-configured (sys_configs) settings.

The Oracle connection parameters are edited from 系统设置 → 数据库配置 (a UI page)
and persisted in the `sys_configs` table. They are deliberately NOT read from
env vars, so an operator can change them at runtime without redeploying.
"""

from dataclasses import dataclass
from typing import Any

# Keys stored in sys_configs for the Oracle connection.
ORACLE_KEYS = (
    "oracle_host",
    "oracle_port",
    "oracle_service",
    "oracle_user",
    "oracle_password",
)

DEFAULT_PORT = "1521"


@dataclass
class OracleConfig:
    host: str = ""
    port: str = DEFAULT_PORT
    service: str = ""
    user: str = ""
    password: str = ""

    @property
    def dsn(self) -> str:
        """Easy Connect DSN: host:port/service (SERVICE_NAME, e.g. hiscdss)."""
        return f"{self.host}:{self.port}/{self.service}"

    def to_dict(self) -> dict[str, str]:
        return {
            "oracle_host": self.host,
            "oracle_port": self.port,
            "oracle_service": self.service,
            "oracle_user": self.user,
            "oracle_password": self.password,
        }

    @property
    def is_complete(self) -> bool:
        return bool(self.host and self.port and self.service and self.user)


def config_from_mapping(mapping: dict[str, Any] | None) -> OracleConfig:
    """Build an OracleConfig from a sys_configs mapping (or any dict)."""
    mapping = mapping or {}
    return OracleConfig(
        host=str(mapping.get("oracle_host") or "").strip(),
        port=str(mapping.get("oracle_port") or DEFAULT_PORT).strip() or DEFAULT_PORT,
        service=str(mapping.get("oracle_service") or "").strip(),
        user=str(mapping.get("oracle_user") or "").strip(),
        password=str(mapping.get("oracle_password") or ""),
    )


def connect(config: OracleConfig) -> "oracledb.Connection":
    """Open an oracledb connection from a page-configured OracleConfig.

    Lazy import: oracledb is only required when an Oracle connection is actually
    attempted, so environments without it (e.g. the Docker image) can still run.
    """
    if not config.is_complete:
        raise ValueError("Oracle 连接未配置完整（需要 主机 / 端口 / 服务名 / 用户名）")
    try:
        import oracledb
    except ImportError:
        raise RuntimeError("未安装 oracledb 依赖，无法连接 Oracle（请执行 pip install oracledb）") from None
    return oracledb.connect(user=config.user, password=config.password, dsn=config.dsn)
