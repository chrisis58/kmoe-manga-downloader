"""5.10 仅验证运行上限和规划前的数值解析，不替代实际预览与提交。"""

import asyncio
import json
from dataclasses import FrozenInstanceError

import pytest

from kmdr import engine as api
from kmdr.engine._accounts import pool as _pool
from kmdr.engine._config.store import ConfigStore

pytestmark = pytest.mark.usefixtures("isolated_target")


class _IntegerSubclass(int):
    pass


def _invalid(error, key):
    assert (error.code, error.diagnostic) == (41, key)
    assert error.__cause__ is error.__context__ is None
    assert "fixture-private" not in repr(error.info)


@pytest.mark.parametrize("key", ["num_workers", "queue_size", "history_limit"])
@pytest.mark.parametrize("value", [0, -1, True, False, 1.0, "1", "fixture-private", _IntegerSubclass(1)])
def test_invalid_startup_releases_exclusive_before_returning(isolated_target, key, value):
    async def exercise():
        invalid = api.KmdrEngine(**{key: value})
        with pytest.raises(api.BusinessError) as exc:
            async with invalid:
                pytest.fail("非法上限不能进入运行态")
        _invalid(exc.value, key)
        assert invalid._opening is invalid._context is None and invalid._closing.done()
        async with api.KmdrEngine(num_workers=1, queue_size=1, history_limit=1):
            assert not isolated_target.exists()

    asyncio.run(exercise())


def test_exclusive_precedes_validation_and_empty_scope_never_opens_config(monkeypatch, isolated_target):
    async def forbidden(target):
        pytest.fail("进入、启动校验或空作用域退出都不能读取配置")

    monkeypatch.setattr(ConfigStore, "open", forbidden)

    async def exercise():
        async with api.KmdrEngine(num_workers=1, queue_size=1, history_limit=1):
            with pytest.raises(api.ConfigInUseError) as busy:
                async with api.KmdrEngine(queue_size=-1):
                    pytest.fail("已占用的目标不能再次进入")
            assert busy.value.code == 14
        with pytest.raises(api.BusinessError) as invalid:
            async with api.KmdrEngine(queue_size=-1):
                pytest.fail("取得独占后必须校验上限")
        _invalid(invalid.value, "queue_size")
        async with api.KmdrEngine():
            assert not isolated_target.exists()

    asyncio.run(exercise())


def _store(path, **options):
    path.write_text(json.dumps({"option": options}), encoding="utf-8")


def _no_scheduler(context, tasks):
    assert set(context._ready) <= {"config"} and not context._pending
    assert not context.plans and context._downloads is None
    assert context._request_slots is None and asyncio.all_tasks() == tasks


@pytest.mark.parametrize("raw", [b"{}", b'{"option":null}', b'{"option":{}}'])
def test_missing_numbers_use_legacy_download_defaults(isolated_target, raw):
    isolated_target.write_bytes(raw)

    async def exercise():
        async with api.KmdrEngine() as engine:
            before = asyncio.all_tasks()
            params = await engine._context.download_parameters(api.DownloadOptions())
            assert (params.num_workers, params.retry) == (8, 3)
            assert params.queue_size is params.history_limit is None
            _no_scheduler(engine._context, before)
        assert isolated_target.read_bytes() == raw

    asyncio.run(exercise())


@pytest.mark.parametrize("value", [-1, False, True, 0.0, "0", "fixture-private", _IntegerSubclass(0)])
def test_invalid_explicit_retry_does_not_read_or_freeze(isolated_target, value):
    async def exercise():
        async with api.KmdrEngine() as engine:
            context = engine._context
            before = asyncio.all_tasks()
            with pytest.raises(api.BusinessError) as exc:
                await context.download_parameters(api.DownloadOptions(retry=value))
            _invalid(exc.value, "retry")
            assert not isolated_target.exists() and context._num_workers is None
            _no_scheduler(context, before)

    asyncio.run(exercise())


@pytest.mark.parametrize("key", ["num_workers", "retry"])
@pytest.mark.parametrize("value", [-1, True, False, None, 1.0, "1", "fixture-private", [], {}])
def test_invalid_stored_number_is_not_a_missing_value(isolated_target, key, value):
    _store(isolated_target, **{key: value})
    original = isolated_target.read_bytes()

    async def exercise():
        async with api.KmdrEngine() as engine:
            context = engine._context
            before = asyncio.all_tasks()
            with pytest.raises(api.BusinessError) as exc:
                await context.download_parameters(api.DownloadOptions())
            _invalid(exc.value, key)
            assert context._num_workers is None
            _no_scheduler(context, before)
        assert isolated_target.read_bytes() == original

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("stored", "override", "retry", "expected"),
    [
        ({"num_workers": 3, "retry": 0}, None, None, (3, 0)),
        ({"num_workers": 3, "retry": 7}, 1, None, (1, 7)),
        ({"num_workers": 0, "retry": 4}, 1, None, (1, 4)),
        ({"num_workers": "fixture-private", "retry": 4}, 1, None, (1, 4)),
        ({"num_workers": 3, "retry": False}, None, 0, (3, 0)),
        ({"num_workers": None, "retry": -1}, 1, 0, (1, 0)),
    ],
)
def test_only_missing_parameters_read_storage(isolated_target, monkeypatch, stored, override, retry, expected):
    _store(isolated_target, **stored, proxy="fixture-private", callback="fixture-private")
    original = isolated_target.read_bytes()
    accessed = []
    number = ConfigStore.download_number

    def read(store, key, default):
        accessed.append(key)
        return number(store, key, default)

    def forbidden(*args):
        pytest.fail("不能经展示视图、代理或凭证读取下载参数")

    monkeypatch.setattr(ConfigStore, "download_number", read)
    for name in ("view", "effective_connection", "login", "members"):
        monkeypatch.setattr(ConfigStore, name, property(forbidden))

    async def exercise():
        options = api.DownloadOptions(retry=retry)
        async with api.KmdrEngine(num_workers=override, queue_size=1, history_limit=1) as engine:
            context = engine._context
            before = asyncio.all_tasks()
            params = await context.download_parameters(options)
            assert (params.num_workers, params.retry) == expected
            assert params.queue_size == params.history_limit == 1
            assert "fixture-private" not in repr(params) and options.retry is retry
            with pytest.raises(FrozenInstanceError):
                params.num_workers = 5
            missing = [key for key, value in (("num_workers", override), ("retry", retry)) if value is None]
            assert sorted(accessed) == missing and bool(context._ready) == bool(missing)
            _no_scheduler(context, before)
        assert isolated_target.read_bytes() == original

    asyncio.run(exercise())


@pytest.mark.parametrize("workers,retry,key", [(0, 1, "num_workers"), (3, -1, "retry"), (3, False, "retry")])
def test_repair_after_rejection_freezes_only_first_valid_limit(isolated_target, workers, retry, key):
    _store(isolated_target, num_workers=workers, retry=retry)

    async def exercise():
        options = api.DownloadOptions()
        async with api.KmdrEngine() as engine:
            resolve = engine._context.download_parameters
            config = engine.get(api.DefaultConfigurer)
            with pytest.raises(api.BusinessError) as exc:
                await resolve(options)
            _invalid(exc.value, key)
            repaired = await config.set_options(api.SetOptionsRequest((("retry", 0),)))
            assert repaired.changed and not repaired.warnings
            await config.set_options(api.SetOptionsRequest((("num_workers", 4),)))
            first = await resolve(options)
            assert (first.num_workers, first.retry) == (4, 0)
            updated = await config.set_options(api.SetOptionsRequest((("num_workers", 6), ("retry", 2))))
            assert updated.changed and not updated.warnings
            with pytest.raises(api.BusinessError) as invalid:
                await resolve(api.DownloadOptions(retry=-1))
            _invalid(invalid.value, "retry")
            later = await resolve(options)
            assert (later.num_workers, later.retry) == (4, 2)
            assert (first.num_workers, first.retry) == (4, 0)
        with pytest.raises(api.BusinessError) as closed:
            await resolve(api.DownloadOptions(retry=0))
        assert closed.value.code == 11
        async with api.KmdrEngine() as restarted:
            fresh = await restarted._context.download_parameters(options)
            assert (fresh.num_workers, fresh.retry) == (6, 2)

    asyncio.run(exercise())


@pytest.mark.parametrize("key,old,integer", [("retry", False, 0), ("retry", 0.0, 0), ("num_workers", True, 1), ("num_workers", 1.0, 1)])
def test_equal_number_with_wrong_json_type_is_repaired_on_disk(isolated_target, key, old, integer):
    _store(isolated_target, **{key: old})

    async def exercise():
        async with api.KmdrEngine() as engine:
            config = engine.get(api.DefaultConfigurer)
            request = api.SetOptionsRequest(((key, str(integer)),))
            assert (await config.set_options(request)).changed
            assert not (await config.set_options(request)).changed
        value = json.loads(isolated_target.read_bytes())["option"][key]
        assert type(value) is int and value == integer
        async with api.KmdrEngine() as restarted:
            params = await restarted._context.download_parameters(api.DownloadOptions())
            assert getattr(params, key) == integer

    asyncio.run(exercise())


@pytest.mark.parametrize("override,expected", [(None, 3), (1, 1)])
def test_concurrent_first_resolution_shares_load_and_reads_worker_limit_once(isolated_target, monkeypatch, override, expected):
    _store(isolated_target, num_workers=3, retry=2)
    opening, number = ConfigStore.open, ConfigStore.download_number

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        opens, reads = [], []

        async def pause(target):
            opens.append(target)
            entered.set()
            await release.wait()
            return await opening(target)

        def observe(config, key, default):
            reads.append(key)
            return number(config, key, default)

        monkeypatch.setattr(ConfigStore, "open", pause)
        monkeypatch.setattr(ConfigStore, "download_number", observe)
        async with api.KmdrEngine(num_workers=override) as engine:
            before = asyncio.all_tasks()
            resolve = engine._context.download_parameters
            waiting = [asyncio.create_task(resolve(api.DownloadOptions())) for _ in range(8)]
            try:
                await entered.wait()
                waiting[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiting[0]
                assert not reads and not any(task.done() for task in waiting[1:])
            finally:
                release.set()
            params = await asyncio.gather(*waiting[1:])
            assert len(opens) == 1 and all((item.num_workers, item.retry) == (expected, 2) for item in params)
            again = await resolve(api.DownloadOptions(retry=0))
            assert (again.num_workers, again.retry) == (expected, 0)
            assert reads.count("num_workers") == (1 if override is None else 0)
            _no_scheduler(engine._context, before)

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_close_while_resolving_does_not_publish_late_limit(isolated_target, monkeypatch):
    _store(isolated_target, num_workers=3)

    async def exercise():
        loaded, release = asyncio.Event(), asyncio.Event()
        async with api.KmdrEngine() as engine:
            context = engine._context
            load = context.config

            async def paused():
                store = await load()
                loaded.set()
                await release.wait()
                return store

            monkeypatch.setattr(context, "config", paused)
            waiting = asyncio.create_task(context.download_parameters(api.DownloadOptions(retry=0)))
            await loaded.wait()
            context.stop()
            release.set()
            with pytest.raises(api.BusinessError) as closed:
                await waiting
            assert closed.value.code == 11 and context._num_workers is None

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_list_refresh_has_its_own_limit_before_and_after_download_resolution(isolated_target, monkeypatch):
    quota = {"reset_day": 1, "total": 10, "used": 0}
    members = [{"username": f"fixture-{i}", "level": 0, "cookies": {}, "user_quota": quota} for i in range(4)]
    isolated_target.write_text(json.dumps({"option": {"num_workers": 3}, "cred_pool": members}), encoding="utf-8")

    async def offline(*args):
        return object()

    monkeypatch.setattr(_pool, "select_gateway", offline)

    async def check(engine, limit):
        reached, release = asyncio.Event(), asyncio.Event()
        active = peak = 0

        async def refresh(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == limit:
                reached.set()
            await release.wait()
            active -= 1
            return ()

        monkeypatch.setattr(await engine._context.accounts(), "refresh_member", refresh)
        manager = engine.get(api.DefaultAccountManager)
        listing = asyncio.create_task(manager.refresh(api.AccountListRequest(num_workers=limit)))
        try:
            await asyncio.wait_for(reached.wait(), timeout=2)
        finally:
            release.set()
            result = await listing
        assert len(result.accounts) == 4 and peak == limit

    async def exercise():
        async with api.KmdrEngine() as engine:
            await check(engine, 2)
            assert engine._context._num_workers is None
            resolve = engine._context.download_parameters
            assert (await resolve(api.DownloadOptions())).num_workers == 3
            await check(engine, 1)
            assert (await resolve(api.DownloadOptions())).num_workers == 3

    asyncio.run(exercise())
