"""服务凭证只在本机专用接口可见，复用配置写锁与独占。"""

import asyncio
import json
from dataclasses import asdict, fields

import pytest

from examples.offline_components import Config
from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialSnapshot
from kmdr.engine._config import store
from tests.lifecycle.test_config_writes import _BlockedReplace

FIRST = api.ServiceToken("a" * 43)
SECOND = api.ServiceToken("b" * 43)


def test_explicit_credential_capability(isolated_target, private_config):
    assert Config()  # 既有第三方配置组件无需实现额外抽象方法。
    assert fields(FIRST)[0].metadata["sensitive"]
    assert FIRST.value not in repr(FIRST)

    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert await credentials.read() is None
            assert "mcp" not in json.loads(isolated_target.read_bytes())
            results = await asyncio.gather(credentials.initialize(FIRST), credentials.initialize(SECOND))
            assert [created for _, created in results].count(True) == 1
            current = await credentials.read()
            assert current in (FIRST, SECOND) and all(token == current for token, _ in results)
            public = await engine.get(api.DefaultConfigurer).read()
            assert "mcp" not in asdict(public) and current.value not in repr((public, asdict(public), credentials, results))
            for method in (credentials.initialize, credentials.replace):
                with pytest.raises(api.BusinessError) as error:
                    await method(current.value)
                assert error.value.code == 41 and current.value not in repr(error.value)
            with pytest.raises(api.BusinessError) as error:
                api.ServiceToken(current.value + "\n")
            assert current.value not in repr(error.value)
        with pytest.raises(api.BusinessError):
            await credentials.read()

    asyncio.run(exercise())


@pytest.mark.parametrize("existing", [False, True])
def test_failed_candidate_never_retried_at_close(isolated_target, private_config, monkeypatch, existing):
    def fail(*args):
        raise OSError(SECOND.value)

    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert await credentials.read() is None
            if existing:
                await credentials.initialize(FIRST)
            original = isolated_target.read_bytes()
            with monkeypatch.context() as patch:
                patch.setattr(store.os, "replace", fail)
                with pytest.raises(api.BusinessError) as error:
                    await (credentials.replace(SECOND) if existing else credentials.initialize(SECOND))
                assert error.value.code == 11 and error.value.__context__ is None
                assert SECOND.value not in repr(error.value)
            assert await credentials.read() == (FIRST if existing else None)
        assert isolated_target.read_bytes() == original
        async with api.KmdrEngine() as reopened:
            assert await reopened.get(api.ServiceCredentials).read() == (FIRST if existing else None)

    asyncio.run(exercise())


@pytest.mark.parametrize("fail", [True, False])
def test_cancel_during_replace_then_login_save(isolated_target, private_config, monkeypatch, fail):
    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            await credentials.initialize(FIRST)
            config = await engine._context.config()
            gate = _BlockedReplace(monkeypatch, isolated_target, fail)
            rotating = asyncio.create_task(credentials.replace(SECOND))
            try:
                await asyncio.wait_for(gate.started.wait(), timeout=5)
                rotating.cancel()
                config.stage_login(CredentialSnapshot({"token": "fixture"}, "fixture"))
                saving = asyncio.create_task(config.save())
                await asyncio.sleep(0)
                rotating.cancel()
                assert not rotating.done() and not saving.done()
                assert json.loads(isolated_target.read_bytes())["mcp"]["access_token"] == FIRST.value
                with pytest.raises(api.ConfigInUseError):
                    async with api.KmdrEngine():
                        pytest.fail("写入未完成时不应释放独占")
            finally:
                gate.release.set()
            with pytest.raises(asyncio.CancelledError):
                await rotating
            assert not await saving and len(gate.snapshots) == 2
        async with api.KmdrEngine() as reopened:
            assert await reopened.get(api.ServiceCredentials).read() == (FIRST if fail else SECOND)
            assert (await reopened._context.config()).login.username == "fixture"

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [False, True])
def test_reset_supersedes_initial_token_on_default_config(isolated_target, private_config, monkeypatch, cancel):
    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert await credentials.read() is None
            config = engine.get(api.DefaultConfigurer)
            await engine._context.accounts()
            original = isolated_target.read_bytes()
            gate = _BlockedReplace(monkeypatch, isolated_target, False)
            enabling = asyncio.create_task(credentials.initialize(FIRST))
            try:
                await asyncio.wait_for(gate.started.wait(), timeout=5)
                clear = asyncio.create_task(config.clear(api.ClearRequest("all")))
                await asyncio.sleep(0)
                if cancel:
                    enabling.cancel()
            finally:
                gate.release.set()
            with pytest.raises(asyncio.CancelledError if cancel else api.BusinessError):
                await enabling
            assert not (await clear).warnings
            assert await credentials.read() is None
        assert isolated_target.read_bytes() == original
        async with api.KmdrEngine() as reopened:
            assert await reopened.get(api.ServiceCredentials).read() is None

    asyncio.run(exercise())


@pytest.mark.parametrize("shared_file", ["original", "temporary", "both"])
def test_extra_reader_warns_once_without_blocking_token(isolated_target, private_config, monkeypatch, caplog, shared_file):
    from kmdr.engine._config import privacy

    def check(path):
        return shared_file == "both" or shared_file == ("original" if path == isolated_target else "temporary")

    monkeypatch.setattr(privacy, "check_private", check)

    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            assert await credentials.read() is None
            assert await credentials.initialize(FIRST) == (FIRST, True)
            assert await credentials.read() == FIRST
            await credentials.replace(SECOND)
            assert await credentials.read() == SECOND

    asyncio.run(exercise())
    assert caplog.text.count("核对文件的读取权限") == 1
    assert all(value not in caplog.text for value in (FIRST.value, SECOND.value, str(isolated_target)))


def test_check_before_writing_or_revealing_secret(isolated_target, private_config, monkeypatch):
    from kmdr.engine._config import privacy

    called = []

    def reject_temporary(path):
        if path != isolated_target:
            called.append(path.stat().st_size)
            raise PermissionError("fixture")

    def reject_all(path):
        raise PermissionError(FIRST.value)

    async def exercise():
        async with api.KmdrEngine() as engine:
            credentials = engine.get(api.ServiceCredentials)
            await credentials.initialize(FIRST)
            monkeypatch.setattr(privacy, "check_private", reject_temporary)
            with pytest.raises(api.BusinessError):
                await credentials.replace(SECOND)
            assert called == [0] and await credentials.read() == FIRST
            monkeypatch.setattr(privacy, "check_private", reject_all)
            with pytest.raises(api.BusinessError) as error:
                await credentials.read()
            assert error.value.__context__ is None and FIRST.value not in repr(error.value)

    asyncio.run(exercise())
