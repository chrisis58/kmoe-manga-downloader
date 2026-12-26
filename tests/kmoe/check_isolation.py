"""用 tests.offline 单独启动；不可与其他 pytest 节点合跑。"""

import os
import runpy
import sys
from pathlib import Path

import pytest

from tests.packaging import expected_root


def test_standalone_example(monkeypatch, capsys, pytestconfig):
    assert Path.home() == Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home" and "kmdr" not in sys.modules
    forbidden = ("kmdr.core", "kmdr.engine", "kmdr.frontend", "kmdr.module", "kmdr.main", "rich", "mcp")
    config = Path.home() / ".kmdr"
    assert not config.exists()

    class NoApplication:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname.startswith(forbidden):
                pytest.fail(f"独立协议不得导入 {fullname}")

    def no_config(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and Path(os.fsdecode(args[0])).name in {".kmdr", ".kmdr.lock"}:
            pytest.fail("独立协议触碰了应用配置或锁文件")

    sys.addaudithook(no_config)
    monkeypatch.setattr(sys, "meta_path", [NoApplication(), *sys.meta_path])
    from kmdr.kmoe.models import BookInfo

    book = BookInfo("b", "书", "/c/b.htm", "", "", "", description="纯文本")
    assert (book.tags, book.region, book.language, book.description) == ((), "", "", "纯文本")
    runpy.run_module("examples.kmoe_offline", run_name="__main__")
    assert Path(sys.modules["kmdr.kmoe.client"].__file__).resolve().is_relative_to(expected_root(pytestconfig))
    assert not any(name.startswith(forbidden) for name in sys.modules)
    assert not config.exists() and not list(Path.cwd().iterdir())
    assert capsys.readouterr() == ("", "")
