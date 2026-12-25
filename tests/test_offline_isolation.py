"""验证离线入口的导入前隔离与越界拦截。"""

import asyncio
import json
import os
import socket
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.offline_support import ACCOUNT, COOKIE, SITE, MockSite, OutsideSandbox

pytestmark = pytest.mark.skipif("KMDR_OFFLINE_ROOT" not in os.environ, reason="通过 python -m tests.offline 验证隔离入口")


def test_isolated_application_paths_and_credentials():
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == Path(os.environ["HOME"]) == Path(os.environ["USERPROFILE"]) == root / "home"
    assert Path.cwd() == Path(os.environ["KMDR_TEST_DIR"]) == root / "downloads"
    assert Path(tempfile.gettempdir()) == Path(os.environ["XDG_RUNTIME_DIR"]) == root / "runtime"
    assert os.environ["KMDR_TEST_LOCK_ID"] == root.name
    assert not any(name.startswith("KMOE_") for name in os.environ)
    isolated_file = root / "home" / ".kmdr"
    if "KMDR_BASELINE_SOURCE" in os.environ:
        from kmdr.core.background import get_log_dir
        from kmdr.core.defaults import Configurer

        assert Path(get_log_dir()) == root / "runtime" / "kmdr"
        assert isolated_file.is_file()  # 仅历史快照要求旧 defaults 导入时创建配置。
        _legacy_file(Configurer, isolated_file)
        return

    from kmdr.engine import DefaultConfigurer, KmdrEngine, SetBaseUrlRequest

    async def exercise():
        async with KmdrEngine() as engine:
            config = engine.get(DefaultConfigurer)
            assert (await config.set_base_url(SetBaseUrlRequest(SITE))).changed
            assert (await config.read()).base_url == SITE

    original = isolated_file.read_bytes() if isolated_file.exists() else None
    try:
        isolated_file.write_text(json.dumps({"cookie": COOKIE, "username": ACCOUNT}), encoding="ascii")
        asyncio.run(exercise())
        sample = json.loads(isolated_file.read_bytes())
        assert sample["cookie"] == COOKIE and sample["username"] == ACCOUNT and sample["base_url"] == SITE
    finally:
        if original is None:
            isolated_file.unlink(missing_ok=True)
        else:
            isolated_file.write_bytes(original)


def _legacy_file(Configurer, isolated_file):
    config = Configurer()
    assert isolated_file.is_file()
    old_cookie, old_url, old_username = config.cookie, config.config.base_url, config.config.username
    try:
        config.cookie = COOKIE
        config.set_base_url(SITE)
        config.config.username = ACCOUNT
        config.update()
        sample = json.loads(isolated_file.read_text(encoding="utf-8"))
        assert sample["cookie"] == COOKIE
        assert sample["base_url"] == SITE
        assert sample["username"] == ACCOUNT
    finally:
        config.cookie = old_cookie
        config.set_base_url(old_url)
        config.config.username = old_username
        config.update()


def test_offline_denies_external_effects():
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    # 仅构造未打开过的目标，不探测真实用户目录或真实站点。
    outside = root.with_name(root.name + "-outside")
    for target in (outside / ".kmdr", outside / ".kmdr.lock", outside / "kmdr_fixture.log"):
        with pytest.raises(OutsideSandbox, match="应用文件"):
            target.open("rb")
    with pytest.raises(OutsideSandbox, match="应用文件"):
        (outside / "download.epub").write_bytes(b"must not write")
    with pytest.raises(OutsideSandbox, match="外部 DNS"):
        socket.getaddrinfo("mock.kmdr.invalid", 443)
    with pytest.raises(OutsideSandbox, match="外部连接"), socket.socket() as sock:
        sock.connect(("192.0.2.1", 443))
    with pytest.raises(OutsideSandbox, match="启动外部进程"):
        subprocess.Popen(["must-not-start"])


def test_mock_site_only_returns_supplied_responses():
    url = f"{SITE}/fixture"
    site = MockSite({url: SimpleNamespace(text=AsyncMock(return_value="虚构响应"))})

    async def exercise():
        async with site.get(url, cookies=COOKIE) as response:
            assert await response.text() == "虚构响应"
        with pytest.raises(AssertionError, match="没有为请求准备离线响应"):
            async with site.get(f"{SITE}/unexpected"):
                pytest.fail("不应返回未配置响应")

    asyncio.run(exercise())
    assert site.requests[0] == (url, {"cookies": COOKIE})
