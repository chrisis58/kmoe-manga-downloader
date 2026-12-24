"""每个场景在独立隔离解释器执行，验证旧入口直到首次实际读镜像才打开配置。"""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("existing", [False, True], ids=["missing", "stored"])
def test_legacy_mirror(existing):
    assert "kmdr" not in sys.modules
    config = Path.home() / ".kmdr"
    assert not config.exists()
    stored = "https://stored.invalid"
    if existing:
        config.write_text(json.dumps({"base_url": stored}), encoding="ascii")
    accesses = []

    def watch(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and Path(os.fsdecode(args[0])).name == ".kmdr":
            accesses.append(args[1])

    sys.addaudithook(watch)
    import kmdr.main  # noqa: F401
    import kmdr.module  # noqa: F401
    from kmdr.core.constants import BASE_URL
    from kmdr.core.context import SessionContext
    from kmdr.core.defaults import base_url_var

    assert not accesses and config.exists() is existing
    session = SessionContext()
    token = base_url_var.set("https://explicit.invalid")
    try:
        assert session._base_url == "https://explicit.invalid"
        assert not accesses and config.exists() is existing
    finally:
        base_url_var.reset(token)

    expected = stored if existing else BASE_URL.DEFAULT.value
    assert session._base_url == expected and config.is_file()
    assert accesses == (["r"] if existing else ["w"])

    async def exercise():
        changed = asyncio.Event()

        async def override():
            session._base_url = "https://local.invalid"
            changed.set()
            return SessionContext()._base_url

        async def observe():
            await changed.wait()
            return session._base_url

        assert await asyncio.gather(override(), observe()) == ["https://local.invalid", expected]
        assert session._base_url == expected

    asyncio.run(exercise())
    assert len(accesses) == 1
