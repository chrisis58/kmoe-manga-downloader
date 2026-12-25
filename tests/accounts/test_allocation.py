"""5.8、5.11、5.12、5.16：用真实账号存储和池控制远端同步、预留、轮转的交错。"""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._accounts import credentials as _credentials
from kmdr.engine._accounts import pool as _pool
from kmdr.engine._accounts import store as _accounts
from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe.errors import ResponseParseError

from .test_refresh import _authenticate, _Station, _status

_START = datetime(2025, 12, 31, 23, 59, 40, tzinfo=_pool._SITE_TIME).timestamp()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=_START)
    for module in (_credentials, _accounts, _pool):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: now.value))
    return now


@pytest.fixture
def install(target, sample, monkeypatch, clock):
    def create(names=("A",), *, vip=False, **changes):
        data = json.loads(sample("pool.utf-8"))
        ordinary = dict(total=200, used=0, reset_day=1, update_at=_START)
        extra = dict(ordinary, total=50, reset_day=2) if vip else None
        data.update(username="A", cookie={"test-token": "A"})
        data["cred_pool"] = [
            dict(username=name, level=3, cookies={"test-token": name}, user_quota=ordinary, vip_quota=extra, order=2, note="备注") for name in names
        ]
        data["cred_pool"][0].update(changes)
        target.write_bytes(json.dumps(data).encode("ascii"))
        return _Station(monkeypatch)

    return create


def test_commit_does_not_extend_download_cooldown_after_reload(install, clock, target):
    async def run():
        site = install(vip=True)
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            ref = accounts.cached().account
            clock.value += 9
            pool.reserve(ref, 100).commit(is_vip=False)
            assert not pool.needs_refresh(accounts.snapshot(ref))  # 阈值本身不触发
            pool.reserve(ref, 1).commit()
            value = accounts.snapshot(ref)
            assert value.vip_quota.unsynced_usage == 1 and value.user_quota.unsynced_usage == 100
            assert accounts._current.committed_at == _START + 9
            assert value.vip_quota.update_at == value.user_quota.update_at == _START
            assert pool.needs_refresh(value) and _pool.recently_synced(value)
            assert await pool.preview(ref, engine._context, api.ConnectionOptions(), 3, 1) == (149, ())
            assert not site.events
        row = json.loads(target.read_bytes())["cred_pool"][0]
        assert row["vip_quota"]["update_at"] == row["user_quota"]["update_at"] == _START
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            ref = accounts.cached().account
            clock.value = _START + 10
            assert not _pool.recently_synced(accounts.snapshot(ref))
            preview = asyncio.create_task(pool.preview(ref, engine._context, api.ConnectionOptions(), 3, 1))
            (await site.next()).accept(100)
            assert await preview == (100, ()) and len(site.calls) == 1
            assert accounts.view(ref).last_sync == clock.value

    asyncio.run(run())


@pytest.mark.parametrize(
    ("changes", "boundary", "after"),
    [({}, 3 * 86400, 0.01), ({"status": "quota_exceeded"}, 19.99, 0.01), ({"quota_known": False}, 0, 0), ({"status": "disabled"}, 0, 4 * 86400)],
)
def test_legacy_snapshot_refresh_boundaries(install, clock, changes, boundary, after):
    async def run():
        install(**changes)
        async with api.KmdrEngine() as engine:
            pool = await engine._context.pool()
            members = pool.members()
            clock.value = _START + boundary
            assert bool(pool.refresh_candidates(members, force=False)) == (changes.get("quota_known") is False)
            clock.value = _START + (boundary + after)
            assert bool(pool.refresh_candidates(members, force=False)) == (changes.get("status") != "disabled")
            assert pool.refresh_candidates(members, force=True) == members

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["known", "unknown", "failed"])
def test_refresh_adopts_remote_balance_without_replaying_or_losing_reservations(install, clock, outcome):
    async def run():
        site = install(vip=True)
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            ref = accounts.cached().account
            early = pool.reserve(ref, 30)
            early.commit()
            held = pool.reserve(ref, 20)
            first = _status(engine)
            pending = await site.next()
            clock.value += 12
            during = pool.reserve(ref, 50)
            during.commit(is_vip=False)
            second = _authenticate(engine)
            await site.entered(2)
            assert len(site.calls) == 1 and pool.reserved(ref) == 20 and pool.available(ref) == 150
            if outcome == "failed":
                pending.response.set_exception(ResponseParseError("PROFILE", "fixture"))
            elif outcome == "unknown":
                pending.accept(None)
            else:
                ordinary, vip = RemoteAllowance(1, 80, 10), RemoteAllowance(2, 40, 10)
                pending.response.set_result(AccountProfile("新资料", 3, True, ordinary, vip, {"test-token": "A"}))
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert len(site.calls) == 1 and pool.reserved(ref) == 20
            value = accounts.snapshot(ref)
            assert (value.note, value.order, value.username) == ("备注", 2, "A")
            assert value is accounts.snapshot(pool.members()[0]) is accounts.snapshot(accounts.current())
            early.rollback()
            during.commit()
            if outcome == "failed":
                assert all(isinstance(error, api.BusinessError) and error.code == 53 for error in results)
                assert value.user_quota.update_at == _START and pool.available(ref) == 150
                assert (value.user_quota.unsynced_usage, value.vip_quota.unsynced_usage) == (50, 30)
            else:
                assert results[0] == results[1].view and results[0].last_sync == clock.value
                if outcome == "known":
                    assert value.user_quota.unsynced_usage == value.vip_quota.unsynced_usage == 0
                    assert pool.available(ref) == 80 and pool.reserve(ref, 81) is None
                else:
                    assert pool.available(ref) is results[0].available_mb is None
                    pool.reserve(ref, 999).rollback()
            held.commit()
            held.commit()
            held.rollback()
            assert pool.reserved(ref) == 0
            if outcome == "known":
                assert pool.available(ref) == 80
                pool.reserve(ref, 5).commit()
                assert pool.available(ref) == 75 and accounts.snapshot(ref).vip_quota.unsynced_usage == 25
        async with api.KmdrEngine() as engine:
            accounts = await engine._context.accounts()
            assert accounts.cached().view.available_mb == {"known": 75, "unknown": None, "failed": 150}[outcome]

    asyncio.run(run())


def test_each_selection_observes_members_order_activation_and_preserves_transactions(install):
    async def run():
        site = install(("A", "B", "C"))
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            manager = engine.get(api.DefaultAccountManager)
            preferred = accounts.cached().account
            held = pool.reserve(preferred, 20)

            def names(ref=None):
                return [accounts.view(candidate).username for candidate in pool.candidates(ref)]

            assert names() == ["A", "B", "C"] and names() == ["B", "C", "A"]
            assert names(preferred) == ["A", "C", "B"]
            await manager.update(api.UpdateAccountRequest("C", order=0))
            assert names() == ["C", "A", "B"]
            assert names(preferred) == ["A", "C", "B"]
            await manager.remove(api.AccountRequest("B"))
            assert names() == ["C", "A"]
            site.issued = "D"
            add = asyncio.create_task(manager.add(api.AddAccountRequest("D", "fixture-password", order=1)))
            (await site.next()).accept()
            assert (await add).changed and names() == ["C", "D", "A"]
            c = pool.members()[1]
            assert (await accounts.invalidate(accounts.capture(c))).changed
            assert names() == ["D", "A"]
            gateway = await engine._context.gateway("https://kxx.moe", api.ConnectionOptions())
            refreshing = asyncio.create_task(accounts.refresh_member(c, gateway, needed=None, abort_batch=asyncio.Event()))
            (await site.next()).accept()
            assert await refreshing == () and names() == ["C", "D", "A"]
            assert pool.reserved(preferred) == 20
            await manager.remove(api.AccountRequest("A"))
            assert names() == ["C", "D"] and names(preferred) == ["A", "C", "D"]
            held.commit()
            held.rollback()
            assert pool.reserved(preferred) == 0 and accounts.view(preferred).available_mb == 180

    asyncio.run(run())


@pytest.mark.parametrize("rejected", [False, True])
@pytest.mark.parametrize("outcome", ["failure", "missing", "success"])
def test_resync_reports_per_volume_even_if_no_reservation_is_made(install, clock, rejected, outcome):
    async def run():
        site = install()
        clock.value += 20
        notices = []
        async with api.KmdrEngine() as engine:
            pool = await engine._context.pool()
            member = pool.members()[0]
            gateway = await engine._context.gateway("https://kxx.moe", api.ConnectionOptions())

            async def execute():
                async with pool.attempt(member, 1 if rejected else 201, gateway, 1, 1, warn=notices.append) as tx:
                    if rejected:
                        assert tx is not None
                        await pool.exhausted(tx, gateway, warn=notices.append)
                    else:
                        assert (tx is None) == (outcome == "failure")

            task = asyncio.create_task(execute())
            call = await site.next()
            if outcome == "failure":
                call.response.set_exception(ResponseParseError("PROFILE_RESPONSE_INVALID", "虚构上游正文"))
                expected = [api.Notice.REFRESH_FAILED]
            elif outcome == "missing":
                call.response.set_result(AccountProfile(None, 3, False, None, None, {"test-token": call.token}, "PROFILE_USER_TOTAL_MISSING"))
                expected = [api.Notice.PROFILE_USER_TOTAL_MISSING]
            else:
                call.accept(220)
                expected = []
            await task
            assert notices == expected and len(site.calls) == 1
            assert pool.reserved(member) == 0 and not pool._running

    asyncio.run(run())


def test_attempt_rechecks_member_after_wait_and_uses_each_ratio(install):
    async def run():
        install(("A", "B"))
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            a, b = pool.members()

            async def try_again():
                async with pool.attempt(b, 50, None, 4, 0.25) as tx:
                    return tx

            async with pool.attempt(b, 10, None, 4, 0.25) as tx:
                assert tx and accounts.snapshot(tx.account).username == "B"
                waiting = asyncio.create_task(try_again())
                await asyncio.sleep(0)
                assert not waiting.done()
                async with pool.attempt(b, 15, None, 4, 0.5) as other:
                    assert other and pool.reserved(b) == 25
                assert pool.reserved(b) == 10
                await accounts.remove("B")
                tx.commit()
            assert await asyncio.wait_for(waiting, 2) is None
            assert not pool._reservations and not pool._running and not pool._waiting
            assert pool.available(a) == 200 and len(pool.members()) == 1

    asyncio.run(run())


@pytest.mark.parametrize("existing", [False, True])
def test_readonly_grants_keep_views_frozen_but_reflect_shared_commits(install, existing):
    async def run():
        site = install()
        site.issued = "A" if existing else "independent"
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            grants = []
            for _ in range(2):
                task = _authenticate(engine, username="A", password="fixture-password", auto_save=False)
                (await site.next()).accept(10)
                grants.append(await task)
            original = accounts.snapshot(grants[0].account)
            tx = pool.reserve(grants[0].account, 7)
            assert pool.available(grants[1].account) == 3
            tx.commit()
            assert original.quota_remaining == 10
            for grant in grants:
                assert grant.view.available_mb == 10 and pool.available(grant.account) == 3
                assert pool.reserve(grant.account, 7) is None
            assert accounts.cached().view.available_mb == (193 if existing else 200)
            if existing:
                status = _status(engine)
                (await site.next()).accept(64)
                assert (await status).available_mb == 64
                assert all(pool.available(grant.account) == 64 for grant in grants)

    asyncio.run(run())


@pytest.mark.parametrize("operation", ["status", "login", "refresh"])
def test_credentials_converge_and_keep_both_sources_pending_usage(install, target, operation):
    async def run():
        site = install()
        data = json.loads(target.read_bytes())
        data["cookie"] = {"test-token": "separate"}
        target.write_bytes(json.dumps(data).encode("ascii"))
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            original = accounts.current()
            member = accounts.members()[0]
            primary = pool.reserve(accounts.bind_attempt(original), 7)
            pending = pool.reserve(member, 13)
            if operation == "refresh":
                request = asyncio.create_task(engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest()))
            else:
                request = _status(engine) if operation == "status" else _authenticate(engine)
            (await site.next()).accept(100, "separate" if operation == "refresh" else "A")
            await request
            current = accounts.cached().account
            assert pool.reserved(current) == 20 and pool.available(current) == 80
            assert pool.reserve(current, 81) is None
            for attempt in (primary, pending):
                with pytest.raises(api.BusinessError) as expired:
                    accounts.validate_attempt(attempt.sent)
                assert expired.value.code == 21
                attempt.commit()
                assert pool.available(current) == 80
            assert not pool._reservations and accounts.cached().view.available_mb == 80
        async with api.KmdrEngine() as restarted:
            accounts = await restarted._context.accounts()
            assert accounts.cached().view.available_mb == 80

    asyncio.run(run())


def test_only_preview_that_waited_for_successful_rotation_can_bind_new_generation(install, clock):
    async def run():
        site = install()
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            cached = accounts.cached().account
            clock.value += 4 * 86400
            preview = asyncio.create_task(pool.preview_for_plan(cached, engine._context, api.ConnectionOptions(), 3, 1))
            (await site.next()).accept(85, "rotated")
            amount, warnings, rebound = await preview
            assert amount == 85 and not warnings and rebound is not cached
            assert accounts.capture(rebound).credential.cookies == {"test-token": "rotated"}
            with pytest.raises(api.BusinessError) as expired:
                accounts.capture(cached)
            assert expired.value.code == 21
            with pytest.raises(api.BusinessError):
                await pool.preview_for_plan(cached, engine._context, api.ConnectionOptions(), 3, 1)
            assert len(site.calls) == 1

    asyncio.run(run())


def test_detached_attempt_revocation_never_affects_readded_member(install, target):
    async def run():
        site = install(("A", "B"))
        async with api.KmdrEngine() as engine:
            accounts, pool = await engine._context.accounts(), await engine._context.pool()
            b = pool.members()[1]
            first, second = pool.reserve(b, 10), pool.reserve(b, 20)
            assert (await accounts.remove("B")).changed
            accounts.validate_attempt(second.sent)
            site.issued = "B"
            adding = asyncio.create_task(engine.get(api.DefaultAccountManager).add(api.AddAccountRequest("B", "fixture-password")))
            (await site.next()).accept(90)
            assert (await adding).changed
            before = target.read_bytes()
            assert (await accounts.invalidate(first.sent)).changed
            with pytest.raises(api.BusinessError) as expired:
                accounts.validate_attempt(second.sent)
            assert expired.value.code == 21 and not (await accounts.invalidate(first.sent)).changed
            first.commit()
            second.rollback()
            fresh = pool.members()[1]
            accounts.validate_attempt(accounts.capture(fresh))
            assert pool.available(fresh) == 90 and not pool._reservations
        assert target.read_bytes() == before

    asyncio.run(run())


def test_pool_joins_partially_created_refresh_tasks(install, monkeypatch):
    async def run():
        site = install(("A", "B"))
        async with api.KmdrEngine() as engine:
            await engine._context.pool()
            create, started, rejected = asyncio.create_task, [], []

            def fail_second(coro, *args, **kwargs):
                if coro.__name__ == "refresh_member":
                    if started:
                        rejected.append(coro)
                        raise RuntimeError("创建失败")
                    started.append(create(coro, *args, **kwargs))
                    return started[0]
                return create(coro, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(asyncio, "create_task", fail_second)
                with pytest.raises(RuntimeError, match="创建失败"):
                    await engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest())
            assert started[0].cancelled() and rejected[0].cr_frame is None and not site.calls

    asyncio.run(run())
