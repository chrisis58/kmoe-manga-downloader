import os
from pathlib import Path

import pytest

if "KMDR_BASELINE_SOURCE" in os.environ:
    collect_ignore_glob = ["test_*.py"]


@pytest.fixture(autouse=True)
def target(tmp_path, monkeypatch):
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and tmp_path.is_relative_to(root)
    assert root.name == os.environ["KMDR_TEST_LOCK_ID"]
    from kmdr.engine._runtime import exclusive as _exclusive

    path = tmp_path / ".kmdr"
    monkeypatch.setattr(_exclusive, "_config_path", lambda: path)
    return path


@pytest.fixture
def sample():
    directory = Path(__file__).parents[1] / "baseline" / "fixtures" / "config"
    return lambda name: (directory / f"{name}.bin").read_bytes()
