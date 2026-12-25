"""每个场景在独立隔离解释器执行，验证命令入口直到首次实际读镜像才打开配置。"""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("existing", [False, True], ids=["missing", "stored"])
def test_legacy_mirror(existing, tmp_path):
    assert "kmdr" not in sys.modules
    assert Path.home() == Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home"
    config = Path.home() / ".kmdr"
    assert not config.exists()
    stored = "https://stored.invalid"
    if existing:
        config.write_text(json.dumps({"base_url": stored}), encoding="ascii")
    probe = tmp_path / "one-read.bin"
    probe.write_bytes(b"fixture")
    single_read, accesses = [], []

    def watch(event, args):
        if event != "open" or not isinstance(args[0], (str, bytes, os.PathLike)):
            return
        path = Path(os.fsdecode(args[0]))
        if path.name == ".kmdr":
            accesses.append(args[1:])
        elif path == probe:
            single_read.append(args[1:])

    sys.addaudithook(watch)
    # 3.9 的 Path.open 通过 opener 调用 os.open，单次读取会多出一个 mode=None 的审计事件。
    # 用同一解释器的单次读取作对照，不能丢弃任意底层打开，也不能把它记作第二次读配置。
    assert probe.read_bytes() == b"fixture"
    assert [mode for mode, flags in single_read] in (["r"], ["r", None])
    import kmdr.main  # noqa: F401
    from kmdr.engine import DefaultConfigurer, KmdrEngine, ListRequest
    from kmdr.frontend.terminal.cli import execute

    assert not accesses and config.exists() is existing
    assert execute(["version"]) == 0
    assert execute([]) == 0
    assert not accesses and config.exists() is existing
    expected = stored if existing else "https://kxx.moe"

    async def exercise():
        async with KmdrEngine() as engine:
            reader = engine.get(DefaultConfigurer)
            request = ListRequest("https://explicit.invalid/c/1.htm")
            assert not accesses and config.exists() is existing
            views = await asyncio.gather(reader.read(), reader.read())
            assert [view.base_url for view in views] == [expected, expected]
            assert request.url == "https://explicit.invalid/c/1.htm"
            assert config.is_file() and (await reader.read()).base_url == expected

    asyncio.run(exercise())
    assert accesses == single_read  # 缺失时先尝试读取，默认配置由临时文件原子发布。
    forbidden = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_TRUNC | os.O_CREAT
    assert all(not flags & forbidden for mode, flags in accesses)
