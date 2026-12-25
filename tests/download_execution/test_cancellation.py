"""不取消阻塞线程来伪造收尾；保留目标占用，按实际发布结果结算。"""

import asyncio
import json
import os
import threading
from pathlib import Path

import aiofiles.threadpool
import pytest
from aiohttp import web

from kmdr import engine as api
from kmdr.engine._transfer import files as _transfer

from .site import BODY, file_for, plan, running, volume


@pytest.mark.parametrize("stage", ["write", "part", "merge", "publish", "callback"])
def test_blocked_file_operation_cancel_then_submit(stage, account_file, monkeypatch, shell):
    path = account_file()
    entered, release = threading.Event(), threading.Event()
    published = stage in ("publish", "callback")
    multipart = stage in ("part", "merge")

    def block():
        entered.set()
        assert release.wait(10)

    if stage in ("write", "part"):
        real_open = aiofiles.threadpool.sync_open

        def opening(*args, **kwargs):
            handle = real_open(*args, **kwargs)
            write = handle.write

            def writing(data):
                block()
                return write(data)

            handle.write = writing
            return handle

        monkeypatch.setattr(aiofiles.threadpool, "sync_open", opening)
    elif stage == "merge":
        merge = _transfer._merge

        def merging(*args):
            block()
            merge(*args)

        monkeypatch.setattr(_transfer, "_merge", merging)
    elif stage == "publish":
        rename = os.rename

        def publish(src, dst):
            if str(dst).endswith(".epub"):
                block()
            rename(src, dst)

        monkeypatch.setattr(_transfer.os, "rename", publish)
    else:

        def callback(*args, **kwargs):
            block()
            raise RuntimeError("private-callback")

        shell.side_effect = callback

    async def run():
        async with running(workers=1) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account, callback="echo {v.name}", disable_multi_part=not multipart)
            target = file_for(p)
            first = await d.submit(p)
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                stopping = await d.cancel_batch(first.batch_id)
                assert stopping.state == api.BatchState.STOPPING and stopping.result is None
                duplicate = await d.submit(p)
                assert duplicate.skipped[0].original_task_id == first.snapshot.tasks[0].task_id
                assert d.get_batch(first.batch_id).result is None
                assert (await d.cancel_batch(first.batch_id)).state == api.BatchState.STOPPING
            finally:
                release.set()
            result = await asyncio.wait_for(d.wait(first.batch_id), 5)
            assert not (await engine._context.pool())._reservations
            assert json.loads(path.read_bytes())["cred_pool"][0]["user_quota"]["unsynced_usage"] == 2
            if published:
                assert result.summary == api.BatchSummary(1, completed=1) and target.read_bytes() == BODY
                assert result.warnings == ((api.Notice.CALLBACK_FAILED,) if stage == "callback" else ())
                assert "private-callback" not in repr(result)
            else:
                assert result.summary == api.BatchSummary(1, cancelled=1) and not target.exists()
                checkpoint = Path(str(target) + (".mp.001.downloading" if multipart else ".downloading"))
                assert checkpoint.read_bytes() == BODY
                shell.assert_not_called()
                # 当前模拟站点不支持从文件末尾之外请求，单流用未满断点重提。
                if not multipart:
                    checkpoint.write_bytes(BODY[:2])
            following = await d.submit(p)
            expected = api.BatchSummary(1, skipped=1) if published else api.BatchSummary(1, completed=1)
            assert (await d.wait(following.batch_id)).summary == expected
            assert target.read_bytes() == BODY
            shell.assert_called_once_with("echo 卷?1", shell=True, check=True)

    asyncio.run(run())


def test_cancel_before_response_rolls_back_and_allows_retry(account_file, shell):
    path = account_file()

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        async def serve(request, call):
            entered.set()
            await release.wait()

        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account, callback="echo {v.name}")
            pool = await engine._context.pool()
            first = await d.submit(p)
            try:
                await asyncio.wait_for(entered.wait(), 5)
                assert pool.reserved(account) == 2
                await d.cancel_batch(first.batch_id)
                assert (await d.wait(first.batch_id)).summary.cancelled == 1
                assert pool.reserved(account) == 0 and pool.available(account) == 200
                assert not file_for(p).exists()
                shell.assert_not_called()
            finally:
                release.set()
            assert (await d.wait((await d.submit(p)).batch_id)).summary.completed == 1
            assert pool.available(account) == 198
            shell.assert_called_once()
        assert json.loads(path.read_bytes())["cred_pool"][0]["user_quota"]["unsynced_usage"] == 2

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["before", "during", "after"])
@pytest.mark.parametrize("by_failure", [False, True])
def test_publish_race_with_stop_or_final_failure(stage, by_failure, account_file, monkeypatch, shell):
    account_file()
    entered, release = threading.Event(), threading.Event()
    rename = os.rename
    merge = _transfer._merge

    def block():
        entered.set()
        assert release.wait(10)

    def merging(*args):
        merge(*args)
        if stage == "before":
            block()

    def publishing(src, dst):
        if stage == "during" and str(dst).endswith(".epub"):
            block()
        rename(src, dst)

    def callback(*args, **kwargs):
        if stage == "after":
            block()
        raise RuntimeError("private-callback")

    monkeypatch.setattr(_transfer, "_merge", merging)
    monkeypatch.setattr(_transfer.os, "rename", publishing)
    shell.side_effect = callback

    async def run():
        async def serve(request, call):
            if call.volume == "02":
                assert await asyncio.to_thread(entered.wait, 5)
                return web.Response(status=403)

        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account, *((volume(1), volume(2)) if by_failure else (volume(1),)), callback="echo {v.name}")
            batch = (await d.submit(p)).batch_id
            target = file_for(p)

            async def stopping():
                async for view in d.watch(batch, min_interval=0):
                    if view.state == api.BatchState.STOPPING:
                        assert view.summary.failed == 1 and view.result is None
                        return
                pytest.fail("未等文件线程收尾就结束了批次")

            try:
                assert await asyncio.to_thread(entered.wait, 5)
                if by_failure:
                    await asyncio.wait_for(stopping(), 5)
                else:
                    assert (await d.cancel_batch(batch)).state == api.BatchState.STOPPING
                assert target.exists() == (stage == "after")
                assert d.get_batch(batch).result is None
            finally:
                release.set()
            result = await asyncio.wait_for(d.wait(batch), 5)
            success = stage != "before"
            assert result.summary == api.BatchSummary(1 + int(by_failure), completed=int(success), failed=int(by_failure), cancelled=int(not success))
            assert result.volumes[0].cancelled_by_failure is (not success and by_failure)
            if by_failure:
                assert result.first_failure.code == 51 and result.volumes[1].error == result.first_failure
            else:
                assert result.first_failure is None
            if success:
                assert target.read_bytes() == BODY and result.warnings == (api.Notice.CALLBACK_FAILED,)
                shell.assert_called_once_with("echo 卷?1", shell=True, check=True)
                assert not list(target.parent.glob("*.downloading"))
            else:
                assert not target.exists()
                assert Path(str(target) + ".mp.001.downloading").read_bytes() == BODY
                assert Path(str(target) + ".mp.downloading").read_bytes() == BODY
                shell.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["merge", "publish"])
def test_engine_exit_keeps_lock_until_threads_have_stopped(stage, account_file, monkeypatch):
    account_file()
    entered, release = threading.Event(), threading.Event()
    original = _transfer._merge if stage == "merge" else os.rename

    def operation(*args):
        if stage == "merge" or str(args[1]).endswith(".epub"):
            entered.set()
            assert release.wait(10)
        original(*args)

    if stage == "merge":
        monkeypatch.setattr(_transfer, "_merge", operation)
    else:
        monkeypatch.setattr(_transfer.os, "rename", operation)

    async def run():
        async with running() as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account)
            await d.submit(p)
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                closing = asyncio.create_task(engine.__aexit__(None, None, None))
                await asyncio.sleep(0)
                with pytest.raises(api.ConfigInUseError):
                    async with api.KmdrEngine():
                        pytest.fail("文件线程未结束时不允许新实例启动")
                assert not closing.done()
            finally:
                release.set()
            await asyncio.wait_for(closing, 5)
            assert file_for(p).exists() == (stage == "publish")
            async with api.KmdrEngine() as restarted:
                assert (await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())).view.available_mb == 198

    asyncio.run(run())
