"""按请求取用认证代理，按计划固定实际连接；公开视图及诊断不含密码。"""

import asyncio
import json
import logging
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._config import store as _config
from kmdr.engine._site import connection as _connection
from kmdr.kmoe.errors import CommunicationError

SAVED = "http://fixture:fixture-secret-saved@proxy.invalid:8118"
OVERRIDE = "http://fixture:fixture-secret-explicit@proxy.invalid:8118"


def test_interleaved_catalog_uses_real_proxy_and_does_not_publish_it(isolated_target, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    original = json.dumps({"option": {"proxy": SAVED}}).encode("ascii")
    isolated_target.write_bytes(original)
    sessions = {}
    constructor = _connection.ClientSession

    def session(**kwargs):
        if kwargs["proxy"] == "fixture-secret-invalid":
            raise ValueError(kwargs["proxy"])
        assert not kwargs["trust_env"]
        result = constructor(**kwargs)
        sessions[result] = kwargs["proxy"]
        return result

    monkeypatch.setattr(_connection, "ClientSession", session)

    async def exercise():
        calls = {}
        started, release = asyncio.Event(), asyncio.Event()

        async def probe(client, *args, **kwargs):
            return str(client._base)

        async def search(client, keyword, page, *, cookies):
            assert cookies is None
            calls[keyword] = client._session
            if keyword == "覆盖":
                started.set()
                await release.wait()
            if keyword == "失败":
                raise CommunicationError(sessions[client._session], status=407)
            return SimpleNamespace(books=(), page=page, total_pages=1)

        monkeypatch.setattr(_connection.KmoeClient, "probe_mirror", probe)
        monkeypatch.setattr(_connection.KmoeClient, "search", search)
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            view = await config.read()
            assert view.proxy_display == "已设置"
            catalog = engine.get(api.DefaultCataloger).catalog
            override = api.CatalogRequest("覆盖", connection=api.ConnectionOptions(proxy=OVERRIDE))
            pending = asyncio.create_task(catalog(override))
            try:
                await started.wait()
                default = await catalog(api.CatalogRequest("已存"))
                with pytest.raises(api.BusinessError) as failed:
                    await catalog(api.CatalogRequest("失败", connection=override.connection))
                assert failed.value.code == 51 and failed.value.__context__ is None
                with pytest.raises(api.BusinessError) as invalid:
                    await catalog(api.CatalogRequest("无效", connection=api.ConnectionOptions(proxy="fixture-secret-invalid")))
                assert (invalid.value.code, invalid.value.diagnostic) == (41, "proxy")
                assert invalid.value.__context__ is None and not pending.done()
            finally:
                release.set()
            result = await pending
            next_page = await catalog(api.CatalogRequest("恢复"))
            assert sessions[calls["覆盖"]] == OVERRIDE and calls["失败"] is calls["覆盖"]
            assert sessions[calls["已存"]] == SAVED and calls["恢复"] is calls["已存"]
            assert len(sessions) == 2 and isolated_target.read_bytes() == original

            def deny(*args):
                raise PermissionError(OVERRIDE)

            with monkeypatch.context() as denied:
                denied.setattr(_config, "_write", deny)
                changed = await config.set_options(api.SetOptionsRequest((("proxy", OVERRIDE),)))
                assert changed.warnings == (api.Notice.SAVE_FAILED,) and isolated_target.read_bytes() == original
            assert (await config.unset(api.UnsetRequest("proxy"))).changed
            direct = await catalog(api.CatalogRequest("直连"))
            assert sessions[calls["直连"]] is None and (await config.read()).proxy_display is None
            public = [asdict(item) for item in (view, changed, result, default, next_page, direct, failed.value.info, invalid.value.info)]
            assert "fixture-secret" not in repr((override, public, failed.value, invalid.value))
        assert all(session.closed for session in sessions)

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
    assert "fixture-secret" not in caplog.text


def test_effective_download_binds_direct_and_inherited_values(isolated_target):
    async def exercise():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            initial = api.DownloadOptions(connection=api.ConnectionOptions(fake_ua=True))
            direct = store.effective_download(initial, retry=0)
            assert (direct.dest, direct.format, direct.retry, direct.callback) == (".", "epub", 0, None)
            assert direct.connection.proxy is None and direct.connection.fake_ua
            site = "https://proxy-test.invalid"
            normal = await engine._context.gateway(site, store.effective_connection(initial.connection))
            assert await engine._context.gateway(site, direct.connection) is normal
            values = {"proxy": SAVED, "format": "mobi", "dest": "虚构目录", "callback": "fixture-secret-callback"}
            await store.update_options(values)
            inherited = store.effective_download(initial, retry=2)
            explicit = store.effective_download(api.DownloadOptions(".", "epub", callback="", connection=api.ConnectionOptions(OVERRIDE)), retry=1)
            assert (inherited.dest, inherited.format, inherited.retry, inherited.callback) == ("虚构目录", "mobi", 2, values["callback"])
            assert (explicit.dest, explicit.format, explicit.retry, explicit.callback) == (".", "epub", 1, "")
            assert store.effective_connection(direct.connection).proxy is None
            assert await engine._context.gateway(site, store.effective_connection(direct.connection)) is normal
            await store.clear_options()
            assert store.effective_connection(inherited.connection).proxy == SAVED
            assert store.effective_connection(explicit.connection).proxy == OVERRIDE
            assert store.effective_connection(initial.connection).proxy is None
            assert "fixture-secret" not in repr((inherited, explicit))

    asyncio.run(exercise())
