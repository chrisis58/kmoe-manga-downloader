"""经回环站点执行真实批次，在已接收的传输中替换文件，根外只放测试哨兵。"""

import asyncio
import gzip
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kmdr import engine as api
from kmdr.engine._runtime import exclusive
from kmdr.engine._transfer import files
from kmdr.engine._transfer.root import RestrictedRoot
from tests.download_execution.site import BODY, Site, file_for, plan, volume


@pytest.fixture
def library(tmp_path, monkeypatch):
    config = tmp_path / ".kmdr"
    monkeypatch.setattr(exclusive, "_config_path", lambda: config)
    member = dict(username="fixture", cookies={"sid": "fixture"}, level=1, user_quota=dict(total=200, used=0, reset_day=1, update_at=time.time()))
    data = dict(username=member["username"], cookie=member["cookies"], cred_pool=[member], option={"retry": 0})
    config.write_text(json.dumps(data), encoding="ascii")
    dest = tmp_path / "书库"
    dest.mkdir()

    @asynccontextmanager
    async def running(handler=None, kind=api.DirectDownloader, *, workers=1):
        site = Site(handler)
        app = web.Application()
        app.router.add_get("/{path:.*}", site.serve)
        policy = api.AccessPolicy(start_dir=str(tmp_path), dest=dest.name)
        async with TestServer(app, host="127.0.0.1") as server, api.KmdrEngine(num_workers=workers, access_policy=policy) as engine:
            await engine.get(api.RestrictedAccess).initialize()
            configured = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(str(server.make_url("/"))))
            assert not configured.warnings
            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            yield engine.get(kind), auth.account, site

    return running


@pytest.fixture
def sentinel(tmp_path):
    path = tmp_path / "根外哨兵"
    path.write_bytes(b"outside!")
    yield path
    assert path.read_bytes() == b"outside!"


def _swap(path, sentinel):
    path.unlink(missing_ok=True)
    os.link(sentinel, path)


@pytest.mark.parametrize("second", ["origin", "path", "unsupported"])
def test_concurrent_rejection_prevents_single_stream_fallback(library, sentinel, monkeypatch, second):
    original = files._part
    monkeypatch.setattr(files, "determine_chunk_size", lambda file_size: 4)

    async def run():
        finished = {}
        loop = asyncio.get_running_loop()

        async def together(request, part, meter, retries):
            try:
                await original(request, part, meter, retries)
            except Exception as exc:
                # 两片均已得到真实结果，按首片先报告不支持范围的顺序唤醒 gather。
                ready = loop.create_future()
                finished[part.number] = ready, exc
                if len(finished) == 2:
                    for number in (1, 2):
                        loop.call_soon(finished[number][0].set_result, None)
                await ready
                raise

        async def respond(request, call):
            if call.span == "bytes=0-3":
                return web.Response(body=BODY)
            if call.span == "bytes=4-7":
                if second == "origin":
                    return web.Response(status=302, headers={"Location": "https://denied.invalid/file"})
                if second == "unsupported":
                    return web.Response(body=BODY)
                _swap(path, sentinel)

        monkeypatch.setattr(files, "_part", together)
        async with library(respond, workers=2) as (downloader, account, site):
            preview = await plan(downloader, account)
            target = file_for(preview)
            path = Path(f"{target}.mp.002.downloading")
            batch = await downloader.submit(preview)
            result = await asyncio.wait_for(downloader.wait(batch.batch_id), 5)
            assert isinstance(finished[1][1], files.RangeNotSupportedError)
            if second == "unsupported":
                assert result.summary.completed == 1 and target.read_bytes() == BODY
                assert site.calls[-1].span is None
            else:
                failure = finished[2][1]
                if second == "origin":
                    assert isinstance(failure, api.BusinessError) and failure.code == 51
                else:
                    assert isinstance(failure, OSError) and path.samefile(sentinel)
                assert result.first_failure is not None and result.first_failure.code == 51
                assert not target.exists() and not downloader.get_batch(batch.batch_id).tasks[0].fell_back
                assert all(call.span is not None for call in site.calls)

    asyncio.run(run())


@pytest.mark.parametrize("multipart", [False, True])
def test_resume_and_skip_in_original_layout(library, tmp_path, monkeypatch, multipart):
    monkeypatch.setattr(files, "determine_chunk_size", lambda file_size: 4)

    async def run():
        async with library(kind=api.FailoverDirectDownloader) as (downloader, account, site):
            preview = await plan(downloader, account, disable_multi_part=not multipart)
            target = file_for(preview)
            assert target == tmp_path / "书库" / "书：样本／A" / "[Kmoe][书：样本／A][卷？1].epub"
            target.parent.mkdir()
            if multipart:
                Path(f"{target}.mp.001.downloading").write_bytes(BODY[:4])
                Path(f"{target}.mp.002.downloading").write_bytes(BODY[4:6])
                Path(f"{target}.mp.downloading").write_bytes(b"stale")
            else:
                Path(f"{target}.downloading").write_bytes(BODY[:2])
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.summary == api.BatchSummary(1, completed=1)
            assert list(target.parent.iterdir()) == [target] and target.read_bytes() == BODY
            again = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert again.summary == api.BatchSummary(1, skipped=1)
            assert [call.span for call in site.calls] == (["bytes=0-0", "bytes=6-7"] if multipart else ["bytes=2-"])

    asyncio.run(run())


@pytest.mark.parametrize("kind", [api.DirectDownloader, api.FailoverDirectDownloader])
def test_queued_target_changed_before_source(library, sentinel, kind):
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold(request, call):
            entered.set()
            await release.wait()

        async with library(hold, kind) as (downloader, account, site):
            preview = await plan(downloader, account, volume(1), volume(2), disable_multi_part=True)
            batch = await downloader.submit(preview)
            try:
                await asyncio.wait_for(entered.wait(), 5)
                assert downloader.get_batch(batch.batch_id).tasks[1].state == api.VolumeState.QUEUED
                _swap(file_for(preview, 2), sentinel)
            finally:
                release.set()
            result = await downloader.wait(batch.batch_id)
            assert result.summary == api.BatchSummary(2, completed=1, failed=1)
            assert result.first_failure.code == 51 and [call.volume for call in site.calls] == ["01"]
            assert file_for(preview, 2).samefile(sentinel)

    asyncio.run(run())


@pytest.mark.parametrize(
    "stage, suffix",
    [
        (files.Phase.DOWNLOADING, ".downloading"),
        (files.Phase.MERGING, ".mp.001.downloading"),
        (files.Phase.MERGING, ".mp.downloading"),
        (files.Phase.PUBLISHING, ".downloading"),
        (files.Phase.PUBLISHING, ""),
    ],
)
def test_swap_before_write_merge_or_publish(library, sentinel, monkeypatch, stage, suffix):
    phase = files.TransferProgress.phase

    async def run():
        async with library() as (downloader, account, _):
            preview = await plan(downloader, account, disable_multi_part=stage is not files.Phase.MERGING)
            target = file_for(preview)
            changed = Path(f"{target}{suffix}")

            def switch(meter, current):
                phase(meter, current)
                if current is stage:
                    _swap(changed, sentinel)

            monkeypatch.setattr(files.TransferProgress, "phase", switch)
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.summary == api.BatchSummary(1, failed=1) and result.first_failure.code == 51
            assert changed.samefile(sentinel) and (not suffix or not target.exists())
            assert str(sentinel) not in repr(result)

    asyncio.run(run())


def test_swap_after_publish_warns_without_changing_success(library, sentinel, monkeypatch, caplog):
    remove_parts = files._remove_parts

    def switch(parts):
        _swap(Path(parts[0].path), sentinel)
        remove_parts(parts)

    monkeypatch.setattr(files, "_remove_parts", switch)

    async def run():
        async with library() as (downloader, account, _):
            preview = await plan(downloader, account)
            target = file_for(preview)
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.summary == api.BatchSummary(1, completed=1) and target.read_bytes() == BODY
            assert Path(f"{target}.mp.001.downloading").samefile(sentinel)
            assert "清理分片失败" in caplog.text and str(target) not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("swap", [False, True])
def test_failed_part_recovery_rechecks_before_truncate(library, sentinel, monkeypatch, swap):
    write_response = files.write_response
    truncate = RestrictedRoot.truncate

    async def interrupted(*args, **kwargs):
        await write_response(*args, **kwargs)
        raise OSError("模拟关闭失败")

    def switch(root, path, length):
        _swap(Path(path), sentinel)
        truncate(root, path, length)

    if swap:
        monkeypatch.setattr(RestrictedRoot, "truncate", switch)
    monkeypatch.setattr(files, "write_response", interrupted)

    async def run():
        async with library() as (downloader, account, _):
            preview = await plan(downloader, account)
            target = file_for(preview)
            target.parent.mkdir()
            part = Path(f"{target}.mp.001.downloading")
            part.write_bytes(BODY[:2])
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            assert result.first_failure.code == 51 and not target.exists()
            assert part.samefile(sentinel) if swap else part.read_bytes() == BODY[:2]

    asyncio.run(run())


@pytest.mark.parametrize("broken", [False, True])
@pytest.mark.parametrize("swap", [False, True])
def test_gzip_staging_rechecks_replace_and_cleanup(library, sentinel, broken, swap, monkeypatch):
    replace, remove = RestrictedRoot.replace, RestrictedRoot.remove

    def before_replace(root, source, checkpoint):
        _swap(Path(checkpoint), sentinel)
        replace(root, source, checkpoint)

    def before_cleanup(root, source):
        _swap(Path(source), sentinel)
        remove(root, source)

    async def encoded(request, call):
        data = gzip.compress(BODY)
        return web.Response(body=data[:-1] if broken else data, headers={"Content-Encoding": "gzip"})

    async def run():
        async with library(encoded) as (downloader, account, _):
            if swap:
                if broken:
                    monkeypatch.setattr(RestrictedRoot, "remove", before_cleanup)
                else:
                    monkeypatch.setattr(RestrictedRoot, "replace", before_replace)
            preview = await plan(downloader, account, disable_multi_part=True)
            target = file_for(preview)
            target.parent.mkdir()
            checkpoint = Path(f"{target}.downloading")
            checkpoint.write_bytes(BODY[:2])
            result = await downloader.wait((await downloader.submit(preview)).batch_id)
            if broken or swap:
                assert result.first_failure.code == 51 and not target.exists()
                assert checkpoint.read_bytes() == BODY[:2] if broken else checkpoint.samefile(sentinel)
            else:
                assert result.summary.completed == 1 and target.read_bytes() == BODY
                assert not checkpoint.exists()
            staging = list(target.parent.glob(".kmdr-*.tmp"))
            if broken and swap:
                assert len(staging) == 1 and staging[0].samefile(sentinel)
            else:
                assert not staging

    asyncio.run(run())


def test_cancel_joins_restricted_write_and_keeps_checkpoint(library, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = RestrictedRoot.open

    def opening(root, path, mode):
        stream = original(root, path, mode)
        write = stream.write

        def blocked(data):
            entered.set()
            assert release.wait(10)
            return write(data)

        stream.write = blocked
        return stream

    async def run():
        async with library() as (downloader, account, _):
            monkeypatch.setattr(RestrictedRoot, "open", opening)
            preview = await plan(downloader, account, disable_multi_part=True)
            batch = await downloader.submit(preview)
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                assert (await downloader.cancel_batch(batch.batch_id)).state == api.BatchState.STOPPING
                await asyncio.sleep(0)
                assert downloader.get_batch(batch.batch_id).result is None
            finally:
                release.set()
            result = await asyncio.wait_for(downloader.wait(batch.batch_id), 5)
            assert result.summary == api.BatchSummary(1, cancelled=1)
            assert not file_for(preview).exists() and Path(f"{file_for(preview)}.downloading").read_bytes() == BODY

    asyncio.run(run())
