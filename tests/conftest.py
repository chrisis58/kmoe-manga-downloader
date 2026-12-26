"""显式选用的配置权限测试替身；冷启动收集不加载应用。"""

import os

import pytest


@pytest.fixture
def private_config(monkeypatch):
    # Windows CI 和受限进程的临时目录可能授权给运行器；仅替换原生授权证据，
    # 文件类型、链接、目标复核及替换照常执行。真实权限检查有独立测试。
    if os.name == "nt":
        from kmdr.engine._config import privacy

        monkeypatch.setattr(privacy, "_check_windows_acl", lambda handle, *, directory: False)
