"""由 tests.offline 单独运行每个节点；不能用已导入旧应用的 pytest 进程代替。"""

import json
import os
import runpy
import sys
from argparse import Namespace
from importlib import import_module
from pathlib import Path

import pytest

from tests.offline_support import SITE

from .test_models import check_models


@pytest.mark.parametrize("first", ["kmdr.kmoe.models", "kmdr.core", "kmdr.core.structure"])
def test_import(first, capsys):
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and "kmdr" not in sys.modules
    config = Path.home() / ".kmdr"
    assert not config.exists()
    forbidden = ("rich", "aiohttp", "kmdr.engine", "kmdr.main", "kmdr.frontend", "kmdr.module")
    assert not any(name.startswith(forbidden) for name in sys.modules)
    if first != "kmdr.kmoe.models":
        config.write_bytes(b"invalid: must never be read")

    def reject_access(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and Path(os.fsdecode(args[0])).name == ".kmdr":
            pytest.fail("模型导入触碰了配置")

    sys.addaudithook(reject_access)
    imported = import_module(first)
    if first == "kmdr.kmoe.models":
        assert "kmdr.core" not in sys.modules
    assert Path(imported.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2] / "src")
    check_models()
    assert not any(name.startswith(forbidden) for name in sys.modules)
    assert {name for name in sys.modules if name.startswith("kmdr.core.")} <= {"kmdr.core.structure", "kmdr.core.error"}
    assert config.exists() == (first != "kmdr.kmoe.models")
    assert capsys.readouterr() == ("", "")


def test_legacy_registration():
    assert Path.home() == Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home" and "kmdr" not in sys.modules
    (Path.home() / ".kmdr").write_text(json.dumps({"base_url": SITE}), encoding="ascii")
    import kmdr.module  # noqa: F401
    from kmdr.core.bases import SESSION_MANAGER

    # 先验证旧业务导入已完成注册，不能靠访问惰性导出补注册。
    assert len(SESSION_MANAGER._modules) == 1
    registered = SESSION_MANAGER._modules[0].cls
    from kmdr.core import KmdrSessionManager

    assert registered is KmdrSessionManager and len(SESSION_MANAGER._modules) == 1
    assert SESSION_MANAGER.get(Namespace())._sorter.sort()[0] == SITE
    assert SESSION_MANAGER.get(Namespace(book_url="https://book.invalid/c/1.htm"))._sorter.sort()[:2] == ["https://book.invalid", SITE]


@pytest.mark.parametrize("sample", ["shared_models", "engine_contracts"])
def test_public_example(sample, capsys):
    assert Path.home() == Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home" and "kmdr" not in sys.modules
    forbidden = ("kmdr.core", "kmdr.main", "kmdr.module", "kmdr.frontend", "rich", "aiohttp")

    class NoApplication:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname.startswith(forbidden):
                pytest.fail(f"公开样例不得导入 {fullname}")

    sys.meta_path.insert(0, NoApplication)
    try:
        runpy.run_module(f"examples.{sample}", run_name="__main__")
    finally:
        sys.meta_path.remove(NoApplication)
    assert Path(sys.modules["kmdr.engine"].__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2] / "src")
    assert not any(name.startswith(forbidden) for name in sys.modules)
    assert not (Path.home() / ".kmdr").exists() and not list(Path.cwd().iterdir())
    assert capsys.readouterr() == ("", "")
