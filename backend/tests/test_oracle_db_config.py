import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.db.database import Database
from app.db.oracle import OracleConfig, config_from_mapping
from app.services.document_service import DocumentService
from app.services.rule_source_service import RuleSourceService
from app.services.sys_config_service import SysConfigService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


class OracleConfigTest(unittest.TestCase):
    def test_dsn_builds_easy_connect_from_tns(self):
        # 对应 HIS_CDSS = (DESCRIPTION = ... (SERVICE_NAME = hiscdss))
        cfg = OracleConfig(
            host="192.168.5.200", port="1521", service="hiscdss",
            user="system", password="oracle",
        )
        self.assertEqual(cfg.dsn, "192.168.5.200:1521/hiscdss")
        self.assertTrue(cfg.is_complete)

    def test_config_from_mapping_defaults_port(self):
        cfg = config_from_mapping(
            {"oracle_host": "192.168.5.200", "oracle_service": "hiscdss", "oracle_user": "system"}
        )
        self.assertEqual(cfg.port, "1521")
        self.assertTrue(cfg.is_complete)

    def test_config_incomplete_without_required_fields(self):
        cfg = config_from_mapping({"oracle_host": "h", "oracle_user": "u"})
        self.assertFalse(cfg.is_complete)


class RuleSourceOracleConfigTest(unittest.TestCase):
    def test_connect_reads_sys_configs_not_env(self):
        """连接参数从 sys_configs 读取（页面配置），不使用 env/settings."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            SysConfigService(db).save_configs_batch(
                {
                    "oracle_host": "192.168.5.200",
                    "oracle_port": "1521",
                    "oracle_service": "hiscdss",
                    "oracle_user": "system",
                    "oracle_password": "oracle",
                }
            )
            service = RuleSourceService(db, settings, DocumentService(db, settings))
            with patch("app.services.rule_source_service.oracle_connect") as mock_connect:
                mock_connect.return_value = object()
                service._connect()
            cfg = mock_connect.call_args[0][0]
            self.assertIsInstance(cfg, OracleConfig)
            self.assertEqual(cfg.dsn, "192.168.5.200:1521/hiscdss")
            self.assertEqual(cfg.user, "system")
            self.assertEqual(cfg.password, "oracle")

    def test_connect_raises_without_config(self):
        """未配置数据库连接时给出明确错误（不再回退 env）."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = RuleSourceService(db, settings, DocumentService(db, settings))
            with self.assertRaises(ValueError) as ctx:
                service._connect()
            self.assertIn("未配置完整", str(ctx.exception))

    def test_sys_config_roundtrip_oracle_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(make_settings(Path(tmp)).sqlite_path)
            service = SysConfigService(db)
            service.save_configs_batch(
                {
                    "oracle_host": "192.168.5.200",
                    "oracle_port": "1521",
                    "oracle_service": "hiscdss",
                    "oracle_user": "system",
                    "oracle_password": "oracle",
                }
            )
            configs = service.get_all_configs()
            self.assertEqual(configs["oracle_host"], "192.168.5.200")
            self.assertEqual(configs["oracle_service"], "hiscdss")
            self.assertEqual(configs["oracle_user"], "system")
            self.assertEqual(configs["oracle_password"], "oracle")


if __name__ == "__main__":
    unittest.main()
