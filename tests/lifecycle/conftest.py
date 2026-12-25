import os
from pathlib import Path

import pytest

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]


@pytest.fixture(autouse=True)
def offline_home(tmp_path):
    # 只使用由隔离启动器建立的私有目录。应用不读取测试变量来改变生产锁名。
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and tmp_path.is_relative_to(root)
    assert root.name == os.environ["KMDR_TEST_LOCK_ID"]


@pytest.fixture
def isolated_target(tmp_path, monkeypatch):
    from kmdr.engine._runtime import exclusive as _exclusive

    source = tmp_path / ".kmdr"
    monkeypatch.setattr(_exclusive, "_config_path", lambda: source)
    return source
