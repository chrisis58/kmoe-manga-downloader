"""用 2.0 真实配置目标产生输出，与独立旧版读取测试使用的固定字节逐一比较。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._accounts import credentials as _credentials
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from tests.compat_accounts.vectors import VECTORS
from tests.packaging import expected_root


@pytest.mark.parametrize("shape", VECTORS)
@pytest.mark.parametrize("codec", ["utf-8", "gbk"])
def test_actual_component_writes_historical_vector(target, sample, monkeypatch, shape, codec, pytestconfig):
    assert Path(api.__file__).resolve().is_relative_to(expected_root(pytestconfig))
    raw = sample(f"{shape}.{codec}")
    target.write_bytes(raw)
    assert not raw.isascii()
    monkeypatch.setattr(_credentials, "time", SimpleNamespace(time=lambda: 1767225600.0))
    builtin = "https://kxx.moe"
    preference = builtin if shape == "cookie-only" else "https://mock.kmdr.invalid"
    calls = []

    async def account(*, cookies):
        calls.append(dict(cookies))
        return AccountProfile("fixture-reader", 4, False, RemoteAllowance(7, 80, 8), None, {"test-token": "fixture-updated"})

    async def probe(*fallbacks, book_url, timeout):
        assert book_url is None and timeout > 0 and "https://mock.kmdr.invalid" not in fallbacks
        return builtin

    async def gateway(base_url, options):
        assert base_url == builtin and options == api.ConnectionOptions()
        return KmoeGateway(SimpleNamespace(account=account, probe_mirror=probe), request_slots=asyncio.Semaphore(1))

    async def run():
        async with api.KmdrEngine() as engine:
            monkeypatch.setattr(engine._context, "gateway", gateway)
            settings = await engine.get(api.DefaultConfigurer).read()
            assert (settings.dest, settings.retry, settings.base_url) == ("C:/离线下载/样本书", 2, preference)
            assert (await engine._context.config()).confirmed_mirror_origin is None
            result = await engine.get(api.DefaultAccountManager).status(api.StatusRequest())
            assert result.available_mb == 72 and not result.warnings
            assert result.username == ("fixture-user" if shape == "pool" else None)
            assert calls == [{"test-token": "fake-only"}]
            assert await engine.get(api.DefaultConfigurer).read() == settings
            assert target.read_bytes() == VECTORS[shape]
        assert target.read_bytes() == VECTORS[shape]

    asyncio.run(run())
