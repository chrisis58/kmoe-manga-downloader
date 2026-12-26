"""在真实回环服务上控制认证响应顺序，不替换刷新、凭证换代或写回逻辑。"""

import asyncio
import json

import pytest

from kmdr.engine._accounts.refresh import Refreshes
from kmdr.engine._accounts.store import AccountStore
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import SiteRejected
from tests.mcp.support import call, connect, post_call, running


def _preview(site):
    return {"book_url": site.book.url, "volume_ids": ["01"], "use_pool": True}


def _profile(sid, total):
    return AccountProfile("离线", 1, False, RemoteAllowance(1, total, 0), None, {"sid": sid})


@pytest.mark.parametrize("first_preview", [False, True])
def test_equivalent_waiters_share_refresh_when_one_disconnects(service_args, download_site, monkeypatch, first_preview):
    site = download_site
    saved = json.loads(site.config.read_bytes())
    saved["cred_pool"][1]["user_quota"]["update_at"] = 1
    site.config.write_text(json.dumps(saved), encoding="ascii")
    joined = asyncio.Queue()
    blocked, release, detached = asyncio.Event(), asyncio.Event(), asyncio.Event()
    preview_received = asyncio.Event()
    run = Refreshes.run

    async def observe(self, identity, gateway, requirement, *args, **kwargs):
        joined.put_nowait((identity, requirement.for_download))
        try:
            return await run(self, identity, gateway, requirement, *args, **kwargs)
        except asyncio.CancelledError:
            detached.set()
            raise

    async def account(self, *, cookies):
        sid = cookies["sid"]
        site.profiles.append(sid)
        if sid == "beta":
            return _profile(sid, 11)
        if len(site.profiles) == 1:
            blocked.set()
            await release.wait()
            return _profile(sid, 7)
        if first_preview:
            # 只在预览已取得池汇总后交付后续在线响应，避免两个合法的快照时点竞速。
            await preview_received.wait()
        return _profile(sid, 9)

    monkeypatch.setattr(Refreshes, "run", observe)
    monkeypatch.setattr(KmoeClient, "account", account)

    async def exercise():
        async with running(*service_args) as url, connect(url) as current, connect(url) as pool:
            name, args = ("plan_download", _preview(site)) if first_preview else ("get_quota", {})
            departing = asyncio.create_task(post_call(url, name, args))
            tasks = [departing]
            try:
                await blocked.wait()
                generation, kind = await joined.get()
                assert kind is first_preview
                quota = asyncio.create_task(call(current, "get_quota", {}))
                preview = asyncio.create_task(call(pool, "plan_download", _preview(site)))
                tasks.extend((quota, preview))
                # 同条件的两个调用必须共享刷新；下载预检可降级，不能把它的结果当成在线配额。
                assert {await joined.get(), await joined.get()} == {(generation, False), (generation, True)}
                departing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await departing
                await detached.wait()
                assert site.profiles == ["alpha"] and not quota.done() and not preview.done()
                release.set()
                pooled = await preview
                preview_received.set()
                single = await quota
                assert single["data"]["available_mb"] == (9 if first_preview else 7)
                assert pooled["data"]["check"]["available_mb"] == (18 if first_preview else 20)
                assert not single["warnings"] and not pooled["warnings"]
                assert site.profiles.count("alpha") == 2 and site.profiles.count("beta") == 1
                assert site.pages == [site.book.url]
            finally:
                release.set()
                preview_received.set()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(asyncio.wait_for(exercise(), 15))
    assert [item["user_quota"]["total"] for item in json.loads(site.config.read_bytes())["cred_pool"]] == [9, 11]


def test_late_quota_cannot_revive_identity_rejected_by_download(service_args, download_site, monkeypatch):
    site = download_site
    source, expire, invalidated = asyncio.Event(), asyncio.Event(), asyncio.Event()
    pending, preview_waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    run, invalidate = Refreshes.run, AccountStore.invalidate

    async def observe(self, identity, gateway, requirement, *args, **kwargs):
        if pending.is_set() and requirement.for_download:
            preview_waiting.set()
        return await run(self, identity, gateway, requirement, *args, **kwargs)

    async def revoked(self, sent):
        result = await invalidate(self, sent)
        if result.changed:
            invalidated.set()
        return result

    async def refer_source(self, *args, cookies, **kwargs):
        assert cookies == {"sid": "alpha"}
        source.set()
        await expire.wait()
        raise SiteRejected("COOKIE_EXPIRED", "虚构的凭证已失效")

    async def account(self, *, cookies):
        site.profiles.append(cookies["sid"])
        if not source.is_set():
            return _profile("alpha", 21)
        pending.set()
        await release.wait()
        return _profile("stale", 999)

    monkeypatch.setattr(Refreshes, "run", observe)
    monkeypatch.setattr(AccountStore, "invalidate", revoked)
    monkeypatch.setattr(KmoeClient, "refer_source", refer_source)
    monkeypatch.setattr(KmoeClient, "account", account)

    async def exercise():
        async with running(*service_args) as url, connect(url) as current, connect(url) as pool:
            tasks = []
            try:
                receipt = await call(current, "submit_download", {**_preview(site), "use_pool": False})
                assert receipt["data"]["batch_id"]
                await source.wait()
                tasks.append(asyncio.create_task(call(current, "get_quota", {}, error=21)))
                await pending.wait()
                tasks.append(asyncio.create_task(call(pool, "plan_download", _preview(site), error=21)))
                await preview_waiting.wait()
                expire.set()
                await invalidated.wait()
                assert not any(task.done() for task in tasks)
                release.set()
                await asyncio.gather(*tasks)
                await call(current, "get_quota", {}, error=21)
                assert site.profiles == ["alpha", "alpha"] and site.pages == [site.book.url]
            finally:
                expire.set()
                release.set()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(asyncio.wait_for(exercise(), 15))
    saved = json.loads(site.config.read_bytes())
    member = saved["cred_pool"][0]
    assert member["status"] == "invalid" and member["user_quota"]["total"] == 21
    assert saved["cookie"] == member["cookies"] == {"sid": "alpha"}


def test_quota_handoff_rechecks_identity_rotated_by_preview(service_args, download_site, monkeypatch):
    site = download_site
    handoff, release = asyncio.Event(), asyncio.Event()
    run = Refreshes.run

    async def delay_result(self, identity, gateway, requirement, *args, **kwargs):
        result = await run(self, identity, gateway, requirement, *args, **kwargs)
        # 旧在线响应已合并，尚未交给等待者。此时另一次预览从站点取得了新 Cookie。
        if not handoff.is_set():
            handoff.set()
            await release.wait()
        return result

    async def account(self, *, cookies):
        site.profiles.append(cookies["sid"])
        return _profile("rotated", 17) if handoff.is_set() else _profile("alpha", 91)

    monkeypatch.setattr(Refreshes, "run", delay_result)
    monkeypatch.setattr(KmoeClient, "account", account)

    async def exercise():
        async with running(*service_args) as url, connect(url) as current, connect(url) as pool:
            old = asyncio.create_task(call(current, "get_quota", {}, error=10))
            try:
                await handoff.wait()
                result = await call(pool, "plan_download", _preview(site))
                assert result["data"]["check"]["available_mb"] == 217 and not old.done()
            finally:
                release.set()
                await old
            fresh = await call(current, "get_quota", {})
            assert fresh["data"]["available_mb"] == 17 and site.profiles == ["alpha", "alpha", "rotated"]

    asyncio.run(asyncio.wait_for(exercise(), 15))
    saved = json.loads(site.config.read_bytes())
    member = saved["cred_pool"][0]
    assert saved["cookie"] == member["cookies"] == {"sid": "rotated"} and member["user_quota"]["total"] == 17
