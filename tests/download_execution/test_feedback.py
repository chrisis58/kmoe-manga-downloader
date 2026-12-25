"""通过公开快照验证执行期间的提示，不依赖终端，也不访问未脱敏的错误。"""

import asyncio
from pathlib import Path

import pytest
from aiohttp import web

from kmdr import engine as api
from kmdr.engine._transfer import files

from .site import BODY, file_for, plan, running, volume


@pytest.mark.parametrize("fallback", [False, True])
def test_resume_and_retry_feedback_survives_fast_transitions(account_file, monkeypatch, fallback):
    account_file()
    monkeypatch.setattr(files, "determine_chunk_size", lambda file_size: 3)
    sleep = asyncio.sleep

    async def run():
        release = asyncio.Event()
        retries = []

        async def serve(request, call):
            if call.span == "bytes=4-5":
                await release.wait()
                if fallback:
                    return web.Response(body=BODY)
            if call.span == (None if fallback else "bytes=4-5") and len(retries) < 2:
                return web.Response(status=503)

        async def backoff(delay, *args, **kwargs):
            if delay == 3:
                task = d.get_batch(batch).tasks[0]
                retries.append((task.retry_count, task.retries_left, task.fell_back))
                delay = 0
            await sleep(delay, *args, **kwargs)

        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account, retry=2)
            target = file_for(p)
            target.parent.mkdir()
            # 第一片完整，第二片仅留首字节，第三片先于第二片完成。
            Path(str(target) + ".mp.001.downloading").write_bytes(BODY[:3])
            Path(str(target) + ".mp.002.downloading").write_bytes(BODY[3:4])
            monkeypatch.setattr(files.asyncio, "sleep", backoff)
            batch = (await d.submit(p)).batch_id

            async def first_completed():
                async for snapshot in d.watch(batch, min_interval=0):
                    if snapshot.tasks[0].completed_parts:
                        assert snapshot.tasks[0].completed_parts == (3,) and snapshot.result is None
                        return
                pytest.fail("第三片完成时没有进度提示")

            try:
                await asyncio.wait_for(first_completed(), 5)
            finally:
                release.set()
            assert (await asyncio.wait_for(d.wait(batch), 5)).summary == api.BatchSummary(1, completed=1)
            task = d.get_batch(batch).tasks[0]
            assert retries == [(1, 2, fallback), (2, 1, fallback)]
            assert (task.retry_count, task.retries_left, task.fell_back) == (2, 1, fallback)
            assert task.completed_parts == ((3,) if fallback else (3, 2))
            assert target.read_bytes() == BODY and (await engine._context.pool()).available(account) == 198

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["expired", "rejected", "insufficient"])
def test_attempt_warnings_survive_switch_or_exhaustion(account_file, reason):
    insufficient = reason == "insufficient"
    account_file(1 if insufficient else 2, age=60)

    async def run():
        switched, release = asyncio.Event(), asyncio.Event()

        async def serve(request, call):
            if call.kind == "account":
                return web.Response(status=403)
            if call.kind == "refer":
                if call.account == "alpha":
                    if reason == "expired":
                        return web.Response(status=302, headers={"Location": "/login.php"})
                    return web.json_response({"code": 403, "msg": "達到下載額度限制"})
                switched.set()
                await release.wait()

        expected = {
            "expired": (api.Notice.ACCOUNT_EXPIRED,),
            "rejected": (api.Notice.QUOTA_REJECTED, api.Notice.REFRESH_FAILED),
            "insufficient": (api.Notice.REFRESH_FAILED,),
        }[reason]
        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverReferViaDownloader)
            p = await plan(d, account, volume(size=201 if insufficient else 2))
            batch = (await d.submit(p)).batch_id
            if not insufficient:
                try:
                    await asyncio.wait_for(switched.wait(), 5)
                    task = d.get_batch(batch).tasks[0]
                    assert task.notices == expected and task.result is None
                finally:
                    release.set()
            result = await asyncio.wait_for(d.wait(batch), 5)
            assert result.warnings == result.volumes[0].warnings == expected
            if insufficient:
                assert result.first_failure.code == 23 and [c.kind for c in site.calls] == ["account"]
            else:
                assert result.summary.completed == 1 and file_for(p).read_bytes() == BODY
            assert not (await engine._context.pool())._reservations

    asyncio.run(run())
