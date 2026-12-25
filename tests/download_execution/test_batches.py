"""交错调用实际批次，不依赖前端、日志或进度订阅进行结算。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web

from kmdr import engine as api
from kmdr.engine._transfer import files as _transfer

from .site import BODY, file_for, plan, running, volume


@pytest.mark.parametrize("workers", [1, 2])
def test_shared_slots(workers, account_file, monkeypatch):
    account_file(2)
    monkeypatch.setattr(_transfer, "determine_chunk_size", lambda file_size: 4)

    async def run():
        reached = asyncio.Event()

        async def serve(request, call):
            if call.kind in ("direct", "file"):
                if site.active == workers:
                    reached.set()
                await asyncio.wait_for(reached.wait(), 5)
                await asyncio.sleep(0)

        async with running(serve, workers=workers) as (engine, alpha, site):
            accounts = await engine._context.accounts()
            beta = accounts.members()[1]
            plans = []
            kinds = (api.ReferViaDownloader, api.FailoverDirectDownloader, api.DirectDownloader, api.FailoverReferViaDownloader)
            for i, kind in enumerate(kinds, 1):
                d = engine.get(kind)
                plans.append(await plan(d, alpha if i % 2 else beta, volume(i), try_multi_part=True, disable_multi_part=i == 1))
            batches = await asyncio.gather(*(d.submit(p) for p in plans))
            results = await asyncio.wait_for(asyncio.gather(*(d.wait(batch.batch_id) for batch in batches)), 10)
            assert all(result.summary == api.BatchSummary(1, completed=1) for result in results)
            assert all(file_for(p, i).read_bytes() == BODY for i, p in enumerate(plans, 1))
            assert site.peak == workers
            for call in site.calls:
                if call.kind == "file":
                    assert call.account is None
                else:
                    assert call.account == ("alpha" if int(call.volume) % 2 else "beta")
            assert accounts.view(alpha).available_mb == 200 and accounts.view(beta).available_mb == 196

    asyncio.run(run())


def test_attempt_limit_comes_from_each_batch(account_file, monkeypatch):
    account_file()

    async def run():
        entered, second_attempt, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def serve(request, call):
            if call.volume == "01":
                entered.set()
                await release.wait()

        async with running(serve, workers=3) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            pool = await engine._context.pool()
            original = pool.attempt
            ratios = []

            @asynccontextmanager
            async def observe(ref, size, gateway, workers, ratio, **kwargs):
                ratios.append((workers, ratio))
                if len(ratios) == 2:
                    second_attempt.set()
                async with original(ref, size, gateway, workers, ratio, **kwargs) as tx:
                    yield tx

            monkeypatch.setattr(pool, "attempt", observe)

            async def submit(index, ratio):
                p = await plan(d, account, volume(index), disable_multi_part=True, per_cred_ratio=ratio)
                return (await d.submit(p)).batch_id

            try:
                first = await submit(1, 0.1)
                await asyncio.wait_for(entered.wait(), 5)
                second = await submit(2, 0.1)
                await asyncio.wait_for(second_attempt.wait(), 5)
                third = await submit(3, 1.0)
                assert (await asyncio.wait_for(d.wait(third), 5)).summary.completed == 1
                assert ratios == [(3, 0.1), (3, 0.1), (3, 1.0)]
                assert [c.volume for c in site.calls] == ["01", "03"]
            finally:
                release.set()
            assert (await d.wait(first)).summary.completed == (await d.wait(second)).summary.completed == 1
            assert not pool._reservations and not pool._running

    asyncio.run(run())


def test_real_reservations_and_commits_straddling_refresh(account_file):
    account_file()

    async def run():
        reserved, release_volume, refreshing, release_profile = (asyncio.Event() for _ in range(4))

        async def serve(request, call):
            if call.kind == "refer" and call.volume == "01":
                reserved.set()
                await release_volume.wait()
            if call.kind == "account":
                refreshing.set()
                await release_profile.wait()

        async with running(serve, workers=3) as (engine, account, site):
            d = engine.get(api.FailoverReferViaDownloader)
            pool = await engine._context.pool()
            manager = engine.get(api.DefaultAccountManager)

            async def submit(index, size):
                return (await d.submit(await plan(d, account, volume(index, size)))).batch_id

            try:
                pending = await submit(1, 20)
                await asyncio.wait_for(reserved.wait(), 5)
                assert pool.reserved(account) == 20 and pool.available(account) == 180
                assert (await d.wait(await submit(2, 5))).summary.completed == 1
                assert pool.available(account) == 175
                query = asyncio.create_task(manager.status(api.StatusRequest()))
                await asyncio.wait_for(refreshing.wait(), 5)
                assert (await d.wait(await submit(3, 10))).summary.completed == 1
                assert pool.available(account) == 165
                release_profile.set()
                assert (await query).available_mb == 100
                assert pool.reserved(account) == 20 and pool.available(account) == 80
            finally:
                release_profile.set()
                release_volume.set()
            assert (await d.wait(pending)).summary.completed == 1
            assert pool.reserved(account) == 0 and pool.available(account) == 80
            assert (await d.wait(await submit(4, 1))).summary.completed == 1 and pool.available(account) == 79
            assert sum(c.kind == "account" for c in site.calls) == 1

    asyncio.run(run())


def test_final_part_failure(account_file, monkeypatch):
    account_file()
    monkeypatch.setattr(_transfer, "determine_chunk_size", lambda file_size: 4)

    async def run():
        sibling, blocked, cleaning, release_cleanup, release_server = (asyncio.Event() for _ in range(5))
        reports = []
        part = _transfer._part

        async def observe(request, piece, meter, retries):
            try:
                return await part(request, piece, meter, retries)
            except asyncio.CancelledError:
                reports.append(meter.report)
                meter.report("failed", 0, None)
                meter.report("failed", 0, None)
                cleaning.set()
                await release_cleanup.wait()
                raise

        monkeypatch.setattr(_transfer, "_part", observe)

        async def serve(request, call):
            if call.volume == "02":
                sibling.set()
                await release_server.wait()
            elif call.volume == "01" and call.span == "bytes=4-7":
                blocked.set()
                await release_server.wait()
            elif call.volume == "01" and call.span == "bytes=0-3":
                await asyncio.wait_for(sibling.wait(), 5)
                await asyncio.wait_for(blocked.wait(), 5)
                return web.Response(status=503)

        async with running(serve, workers=3) as (engine, account, site):
            d = engine.get(api.DirectDownloader)
            p = await plan(d, account, volume(1), volume(2), retry=1)
            batch = (await d.submit(p)).batch_id
            try:
                await asyncio.wait_for(cleaning.wait(), 8)
                assert d.get_batch(batch).result is None
                other = await d.submit(await plan(d, account, volume(3), disable_multi_part=True))
                assert (await asyncio.wait_for(d.wait(other.batch_id), 5)).summary.completed == 1
                release_cleanup.set()
                result = await asyncio.wait_for(d.wait(batch), 5)
            finally:
                release_cleanup.set()
                release_server.set()
            assert sum(call.span == "bytes=0-3" for call in site.calls) == 2
            failed = d.get_batch(batch).tasks[0]
            assert (failed.retry_count, failed.retries_left, failed.completed_parts) == (1, 1, ())
            assert result.summary == api.BatchSummary(2, failed=1, cancelled=1)
            assert result.first_failure.diagnostic == "PART_REQUEST_FAILED"
            assert result.volumes[1].cancelled_by_failure and not file_for(p).exists()
            for report in reports:
                report("failed", 0, None)
                report("completed", 8, 8)
            assert d.get_batch(batch).result is result

    asyncio.run(run())


def test_part_size_mismatch_fails_without_subscriber(account_file, shell):
    account_file()

    async def run():
        async with running() as (engine, account, site):
            d = engine.get(api.DirectDownloader)
            p = await plan(d, account, callback="echo {v.name}")
            target = file_for(p)
            target.parent.mkdir()
            part = Path(str(target) + ".mp.001.downloading")
            part.write_bytes(BODY + b"!")
            batch = (await d.submit(p)).batch_id
            result = await d.wait(batch)
            assert d.get_batch(batch).tasks[0].completed_parts == ()
            assert result.summary == api.BatchSummary(1, failed=1)
            assert result.first_failure.diagnostic == "PART_SIZE_MISMATCH"
            assert part.read_bytes() == BODY + b"!" and not target.exists()
            assert len(site.calls) == 1
            shell.assert_not_called()

    asyncio.run(run())
