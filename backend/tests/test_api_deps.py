"""API 依赖装配回归测试。

历史事故：`deps.py` 中 `_task_service_instance` 声明被误删，抽取端点
（依赖 get_task_service）直接 NameError → 前端「图谱抽取失败」500。
这里的断言防的是这一类"声明缺失/装配断链"，不是测实现细节。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api import deps
from app.core.config import Settings
from app.db.database import Database


def _temp_settings(root: str) -> Settings:
    settings = Settings(
        data_dir=Path(root),
        upload_dir=Path(root) / "uploads",
        parsed_dir=Path(root) / "parsed",
        sqlite_path=Path(root) / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return settings


class ApiDepsTest(unittest.TestCase):
    def test_task_service_singleton(self):
        """get_task_service 可调用且为进程级单例（防声明被误删）。"""
        with tempfile.TemporaryDirectory() as tmp:
            settings = _temp_settings(tmp)
            db = Database(settings.sqlite_path)
            deps._task_service_instance = None
            with patch.object(deps, "get_db", return_value=db), patch.object(
                deps, "get_settings", return_value=settings
            ):
                first = deps.get_task_service()
                second = deps.get_task_service()
            deps._task_service_instance = None
            self.assertIs(first, second)

    def test_basis_standard_service_wired_into_task_service(self):
        """依据标准 provider 创建后必须注入 TaskService（抽取钩子依赖它）。"""
        with tempfile.TemporaryDirectory() as tmp:
            settings = _temp_settings(tmp)
            db = Database(settings.sqlite_path)
            deps._task_service_instance = None
            deps._basis_standard_instance = None
            with patch.object(deps, "get_db", return_value=db), patch.object(
                deps, "get_settings", return_value=settings
            ):
                service = deps.get_basis_standard_service()
                task_service = deps.get_task_service()
            self.assertIs(task_service._basis_standards, service)
            deps._task_service_instance = None
            deps._basis_standard_instance = None
