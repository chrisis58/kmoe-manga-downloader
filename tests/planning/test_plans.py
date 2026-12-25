"""使用当前引擎和真实凭证存储，验证预览、签发与执行之间的边界。"""

import asyncio
import gc
import json
import time
import weakref
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._downloads.planning import PlannedDownloader
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._runtime.context import EngineContext
from kmdr.engine._site import gateway as _gateway
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.errors import CommunicationError
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType


@api.component
class Single(PlannedDownloader):
    strategy = "refer"

    async def _download_volume(self, task, context):
        pytest.fail("预览不应开始执行")


@api.component
class Pool(Single):
    strategy = "direct"
    use_pool = True


@pytest.fixture
def profile(tmp_path, monkeypatch):
    target = tmp_path / ".kmdr"
    monkeypatch.setattr(_exclusive, "_config_path", lambda: target)

    def member(name, amount, status="active"):
        quota = {"total": amount, "used": 0, "reset_day": 1, "update_at": time.time()}
        return {"username": name, "cookies": {"token": name}, "user_quota": quota, "level": 1, "status": status}

    one = member("fixture-A", 6)
    config = {
        "option": {"dest": str(tmp_path), "retry": 2, "callback": "secret-callback"},
        "username": one["username"],
        "cookie": one["cookies"],
        "cred_pool": [one, member("fixture-B", 9), member("fixture-C", 100, "disabled")],
    }
    target.write_text(json.dumps(config), encoding="ascii")
    return target


@pytest.fixture
def details():
    book = BookInfo("1", "书:样本/A", "/c/1.htm", "作者", "", "")
    volumes = tuple(
        VolInfo(str(index), "", False, kind, index, f"卷?{row}", 20, size)
        for row, (kind, index, size) in enumerate([(VolumeType.VOLUME, 10, 8), (VolumeType.SERIALIZED, 20, 4), (VolumeType.EXTRA, 30, 6)], start=1)
    )
    return api.BookDetails(book, volumes)


async def _cached(engine):
    return (await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())).account


@pytest.mark.parametrize("ratio", [0, True, -1, 1.1, float("nan"), "0.5", 0.5, 1])
def test_ratio_is_normalized_once_without_mutating_request(profile, details, ratio):
    async def run():
        async with api.KmdrEngine() as engine:
            options = api.DownloadOptions(per_cred_ratio=ratio)
            account = await _cached(engine)
            plan = await engine.get(api.FailoverDirectDownloader).plan(account, details, api.VolumeSelection(), options)
            valid = type(ratio) in (float, int) and 0 < ratio <= 1
            assert options.per_cred_ratio is ratio
            assert plan.view.warnings.count(api.Notice.RATIO_RESET) == int(not valid)
            assert engine._context.plans[plan].options.per_cred_ratio == (ratio if valid else 1.0)

    asyncio.run(run())


@pytest.mark.parametrize("cls,available", [(Single, 6), (Pool, 15)])
def test_preview_scope_and_binding(profile, details, cls, available, monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("新鲜凭证的预览不应发起站点请求")

    monkeypatch.setattr(EngineContext, "gateway", unexpected)
    directory = profile.parent / "书：样本／A"
    directory.mkdir()
    existing = directory / "[Kmoe][书：样本／A][卷？1].epub"
    existing.write_bytes(b"old")

    async def run():
        async with api.KmdrEngine() as engine:
            account = await _cached(engine)
            downloader = engine.get(cls)
            ids = ["20", "10"]
            choice = api.VolumeSelection(ids=ids)
            ids.clear()
            options = api.DownloadOptions()
            plan = await downloader.plan(account, details, choice, options)
            preview = plan.view
            assert preview.book is details.book and preview.selected == details.volumes[:2]
            assert preview.skipped[0] is details.volumes[0] and preview.pending[0] is details.volumes[1]
            assert preview.estimate_mb == 4 and preview.check == api.QuotaCheck(12, available)
            assert preview.check.insufficient is (cls is Single)
            assert preview.strategy == cls.strategy and preview.use_pool is cls.use_pool
            assert Path(preview.target_path) == directory and preview.format == "epub"
            assert "secret-callback" not in repr(plan) and "fixture-A" not in repr(plan)
            with pytest.raises(FrozenInstanceError):
                preview.check.required_mb = 0
            object.__setattr__(options, "retry", 99)
            await engine.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest((("retry", 7), ("format", "mobi"))))
            binding = engine._context.plans[plan]
            assert binding.options.retry == 2 and binding.options.callback == "secret-callback" and binding.options.format == "epub"
            assert binding.implementation is cls and binding.account is account
            assert Path(binding.targets[0]) == existing and list(directory.iterdir()) == [existing]
            assert existing.read_bytes() == b"old" and engine._context._downloads is None
            if cls is Pool:
                assert (await engine._context.pool()).reserved(account) == 0
            old = weakref.ref(plan)
            del plan
            gc.collect()
            assert old() is None and not engine._context.plans

    asyncio.run(run())


def test_filter_empty_foreign_and_tampered(profile, details):
    async def run():
        async with api.KmdrEngine() as engine:
            old = await _cached(engine)
        async with api.KmdrEngine() as engine:
            current = await _cached(engine)
            downloader = engine.get(Single)

            async def plan(choice, account=current):
                return await downloader.plan(account, details, choice, api.DownloadOptions(format="mobi", retry=0))

            with pytest.raises(api.BusinessError) as foreign:
                await plan(api.VolumeSelection(), old)
            assert foreign.value.code == 21
            with pytest.raises(api.BusinessError) as invalid:
                await plan(api.VolumeSelection(ids={"10", "unknown"}, limit=0))
            assert invalid.value.diagnostic == "selection"
            for choice in (api.VolumeSelection(ids=set()), api.VolumeSelection(indices={2}), api.VolumeSelection(limit=0)):
                empty = await plan(choice)
                assert not empty.view.selected and empty.view.estimate_mb == empty.view.check.required_mb == 0
            a = await plan(api.VolumeSelection(indices={10, 20, 30}, max_size=6, limit=1))
            b = await plan(api.VolumeSelection(vol_type=VolumeType.SERIALIZED, max_size=4, indices={20}))
            assert a.view.selected == b.view.selected == (details.volumes[1],)
            assert a.view.selected[0] is b.view.selected[0] and a.view.format == "mobi"
            for fake in (a.view, replace(a)):
                with pytest.raises(api.InvalidPlanError):
                    await downloader.submit(fake)
            object.__setattr__(a, "view", b.view)
            object.__setattr__(b.view.check, "available_mb", 1)
            for tampered in (a, b):
                with pytest.raises(api.InvalidPlanError):
                    await downloader.submit(tampered)
            assert engine._context._downloads is None

    asyncio.run(run())


@pytest.mark.parametrize("cls", [Single, Pool])
def test_timeout_grant_cannot_rewrite_balance_or_outlive_invalidation(profile, details, cls, monkeypatch):
    calls = []

    class Client:
        async def probe_mirror(self, *args, **kwargs):
            return "https://kxx.moe"

        async def account(self, *, cookies):
            calls.append(cookies["token"])
            if len(calls) == 1:
                entered.set()
                await release.wait()
                raise CommunicationError("模拟超时") from asyncio.TimeoutError()
            return AccountProfile("样本", 2, False, RemoteAllowance(1, 7, 0), None, cookies)

    async def gateway(*args, **kwargs):
        return mock

    monkeypatch.setattr(EngineContext, "gateway", gateway)
    monkeypatch.setattr(_gateway, "_QUERY_BACKOFF", ())

    async def run():
        nonlocal entered, release, mock
        entered, release = asyncio.Event(), asyncio.Event()
        mock = _gateway.KmoeGateway(Client(), request_slots=asyncio.Semaphore(1))
        async with api.KmdrEngine() as engine:
            auth = engine.get(api.DefaultAuthenticator)
            downloader = engine.get(cls)
            pending = asyncio.create_task(auth.authenticate(api.AuthRequest(for_download=True)))
            await asyncio.wait_for(entered.wait(), 2)
            cached = await _cached(engine)
            release.set()
            degraded = await pending
            assert degraded.verification is api.Verification.DEGRADED
            choice, options = api.VolumeSelection(), api.DownloadOptions()
            first, other = await asyncio.gather(*(downloader.plan(ref, details, choice, options) for ref in (degraded.account, cached)))
            assert first.view.check.available_mb is None and not first.view.check.insufficient
            assert api.Notice.INSUFFICIENT not in first.view.warnings
            assert other.view.check.insufficient and other.view.check.available_mb == (6 if cls is Single else 15)
            assert calls == ["fixture-A"]
            verified = await auth.authenticate(api.AuthRequest())
            assert verified.view.available_mb == 7 and calls == ["fixture-A"] * 2
            assert first.view.check.available_mb is None
            accounts = await engine._context.accounts()
            assert not accounts.capture(engine._context.plans[first].account).credential.quota_known
            assert (await accounts.invalidate(accounts.capture(verified.account))).changed
            with pytest.raises(api.BusinessError) as expired:
                await downloader.plan(degraded.account, details, choice, options)
            assert expired.value.code == 21

    entered = release = mock = None
    asyncio.run(run())
