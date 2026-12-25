import io
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.commands import run


@pytest.fixture
def invoke():
    """替身只有作用域和同步 get；每个操作必须显式提供允许取得的实现。"""

    async def call(argv, components, *, tty=False):
        events = []

        @asynccontextmanager
        async def engine(**kwargs):
            events.append(("enter", kwargs))

            def get(cls):
                events.append(cls)
                return components[cls]

            try:
                yield SimpleNamespace(get=get)
            finally:
                events.append("exit")

        output = io.StringIO()
        console = Console(
            file=output,
            width=200,
            force_terminal=tty,
            force_interactive=tty,
            legacy_windows=False,
            log_path=False,
            get_datetime=lambda: datetime(2025, 10, 28, 19, 38, 42),
        )
        args = argument_parser().parse_args(argv)
        result = await run(args, console=console, engine_factory=engine)
        return result, output.getvalue(), events

    return call


@pytest.fixture
def isolated_config():
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home"
    target = root / "home" / ".kmdr"
    original = target.read_bytes() if target.exists() else None
    try:
        target.unlink(missing_ok=True)
        yield target
    finally:
        if original is None:
            target.unlink(missing_ok=True)
        else:
            target.write_bytes(original)
