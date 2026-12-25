"""确认只在用户显式请求的替换成功后生效，普通脏写不能取得代授权限。"""

import asyncio
import json
import threading

import pytest

from kmdr import engine as api
from kmdr.engine._config import store as _config
from tests.compat_accounts.vectors import CONFIRMED, VECTORS, old_rewrite
from tests.offline_support import SITE

KEY = "_kmdr_confirmed_mirror_origin_v1"
OTHER = "https://other.invalid:8443"


def _set(engine, origin):
    return engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(origin))


def _deny(*args):
    raise PermissionError("fixture-secret")


class _BlockWrite:
    """真实写线程只阻塞首笔；测试循环控制它最终成功还是失败。"""

    def __init__(self, monkeypatch, *, fail=False):
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.records = []
        self.write = _config._write
        self.fail = fail
        monkeypatch.setattr(_config, "_write", self)

    def __call__(self, target, payload):
        self.records.append(json.loads(payload))
        if len(self.records) == 1:
            self.loop.call_soon_threadsafe(self.started.set)
            assert self.release.wait(5)
            if self.fail:
                _deny()
        self.write(target, payload)


def test_same_preference_requires_explicit_commit_and_survives_selective_clear(target):
    target.write_bytes(VECTORS["pool"])

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            config = engine.get(api.DefaultConfigurer)
            view = await config.read()
            assert store.base_url == view.base_url == SITE and store.confirmed_mirror_origin is None
            assert not await store.save() and target.read_bytes() == VECTORS["pool"]
            result = await _set(engine, SITE)
            assert result.changed and not result.warnings and store.confirmed_mirror_origin == SITE
            assert not (await _set(engine, SITE)).changed
            assert await config.read() == view and KEY not in repr(view) and not hasattr(view, "confirmed_mirror_origin")
            with pytest.raises(AttributeError):
                store.confirmed_mirror_origin = OTHER
            assert target.read_bytes() == CONFIRMED
        assert target.read_bytes() == CONFIRMED
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            assert store.confirmed_mirror_origin == SITE
            config = engine.get(api.DefaultConfigurer)
            for name in ("option", "cookie"):
                assert (await config.clear(api.ClearRequest(name))).changed
                assert store.confirmed_mirror_origin == json.loads(target.read_bytes())[KEY] == SITE
            assert (await config.clear(api.ClearRequest("all"))).changed
            assert store.confirmed_mirror_origin is None and KEY not in json.loads(target.read_bytes())
        async with api.KmdrEngine() as engine:
            assert (await engine._context.config()).confirmed_mirror_origin is None

    asyncio.run(run())


@pytest.mark.parametrize("codec", ["utf-8", "gbk"])
@pytest.mark.parametrize("revision", ["v1.0.0", "v1.2.5", "v1.3.0", "b91410c"])
def test_old_rewrite_keeps_preference_but_has_no_grant(target, codec, revision):
    data = old_rewrite(revision)
    raw = json.dumps(data, ensure_ascii=False).encode(codec)
    target.write_bytes(raw)

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            assert store.confirmed_mirror_origin is None
            assert store.view().dest == "C:/离线下载/样本书" and store.login.cookies == data["cookie"]
            assert store.base_url == data.get("base_url", "https://kxx.moe")
            if store.members:
                assert store.members[0].note == "测试备注" and store.members[0].order == 2
        assert target.read_bytes() == raw

    asyncio.run(run())


@pytest.mark.parametrize(
    ("address", "marker"),
    [
        (None, "https://kxx.moe"),
        ("", "https://kxx.moe"),
        (SITE, None),
        (SITE, True),
        (SITE, [SITE]),
        (SITE, {"origin": SITE}),
        (SITE, ""),
        (SITE, SITE.upper()),
        (SITE, SITE + "/"),
        (SITE, SITE + ":443"),
        (SITE, "http://mock.kmdr.invalid"),
        (SITE, SITE + ":8443"),
        (SITE, OTHER),
        (SITE + "/book", SITE),
        (SITE + "?x", SITE),
        (SITE + "#", SITE),
        ("https://user@mock.kmdr.invalid", SITE),
    ],
)
def test_read_and_normal_saves_cannot_promote_unmatched_marker(target, address, marker):
    target.write_bytes(json.dumps({"base_url": address, KEY: marker}).encode("ascii"))

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            assert store.confirmed_mirror_origin is None
            assert (await store.update_options({"retry": 1})).changed
            assert store.confirmed_mirror_origin is None
        async with api.KmdrEngine() as engine:
            assert (await engine._context.config()).confirmed_mirror_origin is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("HTTPS://MOCK.KMDR.INVALID:443/", SITE),
        ("http://mock.kmdr.invalid:80", "http://mock.kmdr.invalid"),
        (OTHER + "/", OTHER),
        ("https://[0:0:0:0:0:0:0:1]:443/", "https://[::1]"),
        (SITE + "?secret", None),
        (SITE + "#", None),
        (SITE + "/path", None),
        (SITE + ":99999", None),
        ("https://user:secret@mock.kmdr.invalid", None),
        ("//mock.kmdr.invalid", None),
    ],
)
def test_only_exact_configured_origins_are_confirmed(target, address, expected):
    target.write_bytes(CONFIRMED)

    async def run():
        async with api.KmdrEngine() as engine:
            result = await _set(engine, address)
            assert result.changed and not result.warnings
            store = await engine._context.config()
            assert store.confirmed_mirror_origin == expected
            assert "secret" not in repr(store.view())
        data = json.loads(target.read_bytes())
        assert data["base_url"] == address and data.get(KEY) == expected
        assert (KEY in data) == (expected is not None)
        async with api.KmdrEngine() as engine:
            assert (await engine._context.config()).confirmed_mirror_origin == expected

    asyncio.run(run())


@pytest.mark.parametrize("after_failure", ["ordinary", "close", "explicit"])
@pytest.mark.parametrize("same", [False, True])
def test_failed_confirmation_never_rides_later_writes(target, monkeypatch, after_failure, same):
    before = VECTORS["pool"] if same else CONFIRMED
    desired = SITE if same else OTHER
    target.write_bytes(before)

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            with monkeypatch.context() as denied:
                denied.setattr(_config.os, "replace", _deny)
                failed = await _set(engine, desired)
                assert failed.warnings == (api.Notice.SAVE_FAILED,) and "fixture-secret" not in repr(failed)
                assert store.confirmed_mirror_origin is None and target.read_bytes() == before
            if after_failure == "ordinary":
                await engine.get(api.DefaultAccountManager).update(api.UpdateAccountRequest("fixture-user", note="更新"))
                assert store.confirmed_mirror_origin is None
            elif after_failure == "explicit":
                retry = await _set(engine, desired)
                assert retry.changed and not retry.warnings and store.confirmed_mirror_origin == desired
        record = json.loads(target.read_bytes())
        assert record["base_url"] == desired
        assert (KEY in record) == (after_failure == "explicit")
        async with api.KmdrEngine() as engine:
            assert (await engine._context.config()).confirmed_mirror_origin == (desired if after_failure == "explicit" else None)

    asyncio.run(run())


@pytest.mark.parametrize("fail", [False, True])
def test_confirmation_waits_for_actual_write_and_preserves_concurrent_changes(target, monkeypatch, fail):
    target.write_bytes(CONFIRMED)

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            await engine._context.accounts()
            gate = _BlockWrite(monkeypatch, fail=fail)
            setting = asyncio.create_task(_set(engine, OTHER))
            try:
                await asyncio.wait_for(gate.started.wait(), 3)
                assert gate.records[0][KEY] == OTHER and store.base_url == OTHER and store.confirmed_mirror_origin is None
                queued = asyncio.create_task(_set(engine, SITE))
                await asyncio.sleep(0)
                queued.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await queued
                assert store.base_url == OTHER and len(gate.records) == 1
                manager = engine.get(api.DefaultAccountManager)
                options = asyncio.create_task(store.update_options({"retry": 0}))
                member = asyncio.create_task(manager.update(api.UpdateAccountRequest("fixture-user", note="并发备注")))
                for _ in range(2):
                    setting.cancel()
                    await asyncio.sleep(0)
                    assert not setting.done() and store.confirmed_mirror_origin is None
                    assert len(gate.records) == 1 and target.read_bytes() == CONFIRMED
            finally:
                gate.release.set()
            with pytest.raises(asyncio.CancelledError):
                await setting
            results = await asyncio.gather(options, member)
            assert all(item.changed and not item.warnings for item in results)
            assert store.confirmed_mirror_origin == (None if fail else OTHER)
        assert len(gate.records) == 2
        data = json.loads(target.read_bytes())
        assert data == gate.records[-1] and data["base_url"] == OTHER and (KEY in data) != fail
        assert data["option"]["retry"] == 0 and data["cred_pool"][0]["note"] == "并发备注"
        async with api.KmdrEngine() as engine:
            assert (await engine._context.config()).confirmed_mirror_origin == (None if fail else OTHER)

    asyncio.run(run())


def test_reset_supersedes_running_and_queued_confirmations_including_aba(target, monkeypatch):
    target.write_bytes(CONFIRMED)

    async def run():
        async with api.KmdrEngine() as engine:
            store = await engine._context.config()
            await engine._context.accounts()
            gate = _BlockWrite(monkeypatch)
            first = asyncio.create_task(_set(engine, OTHER))
            try:
                await asyncio.wait_for(gate.started.wait(), 3)
                back = asyncio.create_task(_set(engine, SITE))
                await asyncio.sleep(0)
                clear = asyncio.create_task(engine.get(api.DefaultConfigurer).clear(api.ClearRequest("all")))
                await asyncio.sleep(0)
                assert not clear.done() and not back.done() and store.confirmed_mirror_origin is None
            finally:
                gate.release.set()
            await asyncio.wait_for(asyncio.gather(first, back, clear), 3)
            assert store.confirmed_mirror_origin is None and len(gate.records) == 2
        assert json.loads(target.read_bytes()) == dict.fromkeys(("option", "base_url", "username", "cookie", "cred_pool"))

    asyncio.run(run())
