"""这些迁移对照只断言固定的 1.x 快照，不约束 2.0 的内部实现。"""

import atexit
import copy
import json
import os
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.progress import Progress

from tests.offline_support import ACCOUNT, COOKIE, SITE, mock_response


@pytest.fixture(autouse=True)
def baseline_source():
    if "KMDR_BASELINE_SOURCE" not in os.environ:
        pytest.skip("旧版对照使用 python -B -m tests.offline --baseline")
    import kmdr

    assert Path(kmdr.__file__).resolve() == Path(os.environ["KMDR_BASELINE_SOURCE"]) / "kmdr" / "__init__.py"


@pytest.fixture
def run_cli(monkeypatch, capsys):
    """使用旧入口；每次调用重置解析器、输出模式和退出回调。"""
    from kmdr.core import console, defaults
    from kmdr.main import entry_point

    monkeypatch.setattr(atexit, "register", lambda fn: fn)
    monkeypatch.setattr(sys, "argv", ["kmdr"])
    monkeypatch.setattr(defaults, "parser", None)
    monkeypatch.setattr(console, "_current_mode", console.OutputMode.INTERACTIVE)
    monkeypatch.setattr(console, "_is_verbose", False)
    monkeypatch.setattr(console, "_emit_payload", None)

    def run(*args, terminal=False):
        capsys.readouterr()
        output = StringIO()
        argv = ["kmdr", *args]
        monkeypatch.setattr(sys, "argv", argv)
        monkeypatch.setattr(defaults, "parser", None)
        terminal_console = Console(file=output, force_terminal=terminal, force_interactive=terminal, color_system=None, width=150)
        monkeypatch.setattr(console, "_console", terminal_console)
        monkeypatch.setattr(console, "_emit_payload", None)
        monkeypatch.setattr(console, "_current_mode", console.OutputMode.INTERACTIVE)
        exit_code = 0
        try:
            entry_point()
        except SystemExit as exc:
            exit_code = exc.code
        console._flush_emit()
        std = capsys.readouterr()
        text = std.out + output.getvalue()
        events = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
        return exit_code, text, std.err, events

    return run


@pytest.fixture
def restored_config(monkeypatch):
    from kmdr.core.defaults import Configurer

    configurer = Configurer()
    original = configurer.config
    monkeypatch.setattr(configurer, "_config", copy.deepcopy(original))
    try:
        yield configurer
    finally:
        configurer._config = original
        configurer.update()


@pytest.fixture
def download_sample(monkeypatch):
    from kmdr.core import console, context
    from kmdr.core.constants import API_ROUTE, BookFormat
    from kmdr.core.structure import BookInfo, Credential, QuotaInfo, VolInfo, VolumeType

    monkeypatch.setattr(console, "_console", Console(file=StringIO(), width=140))
    monkeypatch.setattr(console, "_current_mode", console.OutputMode.TOOLCALL)
    monkeypatch.setattr(console, "_emit_payload", None)
    monkeypatch.setattr(context, "_lazy_progress", Progress(disable=True))
    monkeypatch.setattr(context, "_lazy_cred_pool", None)
    book = BookInfo("123", "样本书", f"{SITE}/c/123.htm", "虚构作者", "", "")

    def volume(index, size):
        return VolInfo(f"{index:02d}", "", False, VolumeType.VOLUME, index, f"卷{index}", 1, size)

    def cred(total, name=ACCOUNT, known=True, **kwargs):
        return Credential(name, COOKIE.copy(), QuotaInfo(1, total, 0), 2, quota_known=known, **kwargs)

    def source(vol):
        return API_ROUTE.GETDOWNURL.format(book_id=book.id, volume_id=vol.id, book_format=BookFormat.EPUB.value, is_vip=0)

    return SimpleNamespace(book=book, volume=volume, cred=cred, source=source, response=mock_response)
