"""默认仅收集不依赖 SDK 的隔离自测。"""

import os
import socket

import pytest


def pytest_ignore_collect(collection_path, config):
    if "KMDR_BASELINE_SOURCE" in os.environ:
        return True
    if collection_path.name != "test_isolation.py" and not config.getoption("--mcp", default=False):
        return True
    return None


@pytest.fixture(autouse=True)
def _require_offline(request):
    # pytest 对显式点名的文件不调用 pytest_ignore_collect。
    if "KMDR_OFFLINE_ROOT" not in os.environ or "KMDR_BASELINE_SOURCE" in os.environ:
        pytest.skip("仅通过 python -B -m tests.offline 验证当前版本")
    if request.node.path.name != "test_isolation.py" and not request.config.getoption("--mcp"):
        pytest.fail("服务用例须通过 python -B -m tests.offline --mcp 运行")


@pytest.fixture
def service_args(tmp_path, private_config, monkeypatch):
    """测试客户端与启动者共用已绑定的回环端口；令牌仅存在于临时用户目录。"""
    import json

    from kmdr.frontend.mcp.local.cli import argument_parser

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    config = home / ".kmdr"
    config.touch(mode=0o600)
    config.write_text(json.dumps({"mcp": {"access_token": "A" * 43}}), encoding="ascii")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        args = argument_parser().parse_args(["serve", "--port", str(listener.getsockname()[1]), "--dest", str(tmp_path)])
        yield args, listener


@pytest.fixture
def download_site(service_args, monkeypatch):
    """虚构的站点资料；真实配置、认证、额度刷新、规划和接收由引擎处理。"""
    import json
    import time
    from pathlib import Path
    from types import SimpleNamespace

    from kmdr.kmoe._account import AccountProfile, RemoteAllowance
    from kmdr.kmoe._pages import BookDetails
    from kmdr.kmoe.client import KmoeClient
    from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

    config = Path.home() / ".kmdr"
    data = json.loads(config.read_bytes())
    balances = {"alpha": 200, "beta": 200}
    members = [
        {
            "username": name,
            "cookies": {"sid": name},
            "level": 1,
            "user_quota": {"reset_day": 1, "total": balance, "used": 0, "update_at": time.time()},
            "order": i,
        }
        for i, (name, balance) in enumerate(balances.items(), 1)
    ]
    data.update(username="alpha", cookie={"sid": "alpha"}, cred_pool=members, option={"retry": 0, "num_workers": 1, "format": "epub"})
    config.write_text(json.dumps(data), encoding="ascii")

    def target(key):
        volume = next(item for item in state.volumes if item.id == key)
        return Path(service_args[0].dest) / state.book.name / f"[Kmoe][{state.book.name}][{volume.name}].epub"

    state = SimpleNamespace(
        config=config,
        balances=balances,
        profiles=[],
        pages=[],
        book=BookInfo("A", "测试书", "/c/A.htm", "匿名", "", ""),
        volumes=tuple(VolInfo(f"0{i}", "fixture-private", i == 3, VolumeType.VOLUME, i, f"第{n}卷", 8, i + 1.0) for i, n in enumerate("一二三", 1)),
        target=target,
    )

    async def probe(*args, **kwargs):
        return "https://kxx.moe"

    async def account(self, *, cookies):
        sid = cookies["sid"]
        state.profiles.append(sid)
        return AccountProfile("匿名", 1, False, RemoteAllowance(1, state.balances[sid], 0), None, dict(cookies))

    async def details(self, url, **kwargs):
        state.pages.append(url)
        return BookDetails(state.book, state.volumes)

    monkeypatch.setattr(KmoeClient, "probe_mirror", probe)
    monkeypatch.setattr(KmoeClient, "account", account)
    monkeypatch.setattr(KmoeClient, "book_details", details)
    return state
