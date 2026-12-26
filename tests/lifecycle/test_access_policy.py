"""公开受限操作不把连接、配置或放宽规则的能力交给请求。"""

import asyncio
import threading
from dataclasses import FrozenInstanceError

import pytest

from kmdr import engine as api


@pytest.mark.parametrize(
    "origin",
    [
        "http://cdn.example",
        "//cdn.example",
        "https://a@cdn.example",
        "https://*.example",
        "https://cdn.example/path",
        "https://cdn.example?key=1",
        "https://cdn.example:0",
        "",
    ],
)
def test_file_origin_must_be_exact_https(tmp_path, origin):
    with pytest.raises(api.BusinessError) as failure:
        api.AccessPolicy(str(tmp_path), file_origins=(origin,))
    assert failure.value.code == 41


@pytest.mark.parametrize("dest", ["../", "missing/..", "./sub/../../"])
def test_no_parent_before_canonicalizing(tmp_path, isolated_target, dest):
    async def exercise():
        async with api.KmdrEngine(access_policy=api.AccessPolicy(str(tmp_path), dest)) as engine:
            with pytest.raises(api.BusinessError) as failure:
                await engine.get(api.RestrictedAccess).initialize()
            assert failure.value.code == 41

    asyncio.run(exercise())


def test_close_joins_cancelled_directory_probe(tmp_path, isolated_target, monkeypatch):
    from kmdr.engine._transfer import root

    entered, release = threading.Event(), threading.Event()
    remove = root._native.remove

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        remove(*args)

    monkeypatch.setattr(root._native, "remove", blocked)

    async def exercise():
        async def scope():
            async with api.KmdrEngine(access_policy=api.AccessPolicy(str(tmp_path))) as engine:
                await engine.get(api.RestrictedAccess).initialize()

        task = asyncio.create_task(scope())
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
            with pytest.raises(api.ConfigInUseError):
                async with api.KmdrEngine():
                    pytest.fail("探针未收尾前不能放开配置独占")
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not list(tmp_path.glob(".kmdr-*.tmp"))
        async with api.KmdrEngine():
            pass

    asyncio.run(exercise())


def test_restricted_scope_requires_initialization(tmp_path, isolated_target):
    async def exercise():
        async with api.KmdrEngine(access_policy=api.AccessPolicy(str(tmp_path))) as engine:
            access = engine.get(api.RestrictedAccess)
            with pytest.raises(api.BusinessError) as error:
                await access.validate_book_url("/c/A.htm")
            assert error.value.code == 11
            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.DefaultLister).list(api.ListRequest("/c/A.htm"))
            assert error.value.code == 11
            assert not isolated_target.exists()
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as error:
                await engine.get(api.RestrictedAccess).initialize()
            assert error.value.code == 11

    asyncio.run(exercise())


def test_restricted_scope_public_contract(tmp_path, isolated_target):
    async def exercise():
        policy = api.AccessPolicy(str(tmp_path), file_origins=("https://CDN.example:443", "https://cdn.example"))
        assert policy.file_origins == ("https://cdn.example",)
        async with api.KmdrEngine(access_policy=policy) as engine:
            access = engine.get(api.RestrictedAccess)
            first, second = await asyncio.gather(access.initialize(), access.initialize())
            assert first is second and first.source == "cwd" and first.path == str(tmp_path)
            with pytest.raises(FrozenInstanceError):
                policy.file_origins = ()
            with pytest.raises(FrozenInstanceError):
                first.path = "other"
            for url in ["/c/0z.htm", "./m/c/A.htm?from=search#volumes", "//kxx.moe/c/Z.htm", "https://KXX.moe:443/c/Z.htm"]:
                assert await access.validate_book_url(url) == url
            for url in ["001", "//cdn.example/c/A.htm", "https://kxx.moe:444/c/z.htm", "/c/z.htm?extra=1", "https://user@kxx.moe/c/A.htm"]:
                with pytest.raises(api.BusinessError) as error:
                    await access.validate_book_url(url)
                assert error.value.code == 41 and url not in repr(error.value)
            assert await access.initialize() is first
        with pytest.raises(api.BusinessError):
            await access.validate_book_url("/c/A.htm")

    asyncio.run(exercise())
