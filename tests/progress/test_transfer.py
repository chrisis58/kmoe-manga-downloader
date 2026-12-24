import asyncio
import gzip
import io
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiofiles.threadpool
import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from rich.progress import Progress

from examples.progress_stream import main
from kmdr.engine._progress import BatchProgress
from kmdr.engine.views import BatchState, VolumeResult, VolumeState
from kmdr.kmoe.models import VolInfo, VolumeType
from kmdr.module.downloader import download_utils as transfer

URL = "https://invalid.test/SENTINEL"


class Response:
    def __init__(self, *chunks, headers=None, status=206):
        self.headers = headers or {}
        self.chunks = chunks
        self.status = status
        self.content = self
        self.request_info = SimpleNamespace(headers={})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def raise_for_status(self):
        pass

    async def iter_chunked(self, size):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def test_example():
    assert asyncio.run(main()).result is None


@pytest.mark.parametrize("multipart", [False, True])
def test_legacy_without_report(tmp_path, monkeypatch, multipart):
    monkeypatch.setattr(transfer, "_HEAD_SEMAPHORE", None)
    site, callback = Mock(), Mock()
    probe = [Response(headers={"Content-Range": "bytes 0-0/4"})] if multipart else []
    site.get.side_effect = [*probe, Response(b"cd", headers={"Content-Length": "2", "Content-Range": "bytes 2-3/4"})]
    suffix = ".mp.001.downloading" if multipart else ".downloading"
    (tmp_path / ("v" + suffix)).write_bytes(b"ab")
    download = transfer.download_file_multipart if multipart else transfer.download_file

    async def exercise():
        await download(site, asyncio.Semaphore(1), Progress(disable=True), URL, str(tmp_path), "v", callback=callback)
        await download(site, asyncio.Semaphore(1), Progress(disable=True), URL, str(tmp_path), "v", callback=callback)

    asyncio.run(exercise())
    assert (tmp_path / "v").read_bytes() == b"abcd"
    callback.assert_called_once_with()


@pytest.mark.parametrize("resume", [False, True])
def test_stream(tmp_path, monkeypatch, resume):
    monkeypatch.setattr(transfer.asyncio, "sleep", AsyncMock())
    (tmp_path / "v.downloading").write_bytes(b"ab")
    site = Mock()
    site.get.side_effect = (
        [Response(b"c", OSError(URL), headers={"Content-Range": "bytes 2-3/*"}), Response(b"d", headers={"Content-Range": "bytes 3-3/4"})]
        if resume
        else [Response(b"c", OSError(URL), status=200), Response(b"abcd", status=200, headers={"content-length": "4"})]
    )
    reports = []
    callback = Mock()

    async def exercise():
        await transfer.download_file(
            site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", resumable=resume, callback=callback, report=lambda *args: reports.append(args)
        )

    asyncio.run(exercise())
    assert (tmp_path / "v").read_bytes() == b"abcd"
    assert reports == [
        ("waiting", 0, None),
        ("downloading", 2 if resume else 0, None),
        ("downloading", 3 if resume else 1, None),
        ("retrying", 3 if resume else 0, None),
        ("downloading", 3 if resume else 0, 4),
        ("downloading", 4, 4),
        ("publishing", 4, 4),
    ]
    assert site.get.call_args.kwargs["headers"].get("Range") == ("bytes=3-" if resume else None)
    callback.assert_called_once_with()


@pytest.mark.parametrize("fallback", [False, True])
def test_parts(tmp_path, monkeypatch, fallback):
    monkeypatch.setattr(transfer.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(transfer, "determine_chunk_size", lambda **kwargs: 4)
    monkeypatch.setattr(transfer, "_HEAD_SEMAPHORE", None)
    (tmp_path / "v.mp.001.downloading").write_bytes(b"a")
    callback, status = Mock(), Mock()
    reports = []

    async def exercise():
        first, second = asyncio.Event(), asyncio.Event()

        class First(Response):
            async def iter_chunked(self, size):
                yield b"b"
                first.set()
                await second.wait()
                if fallback:
                    raise transfer.RangeNotSupportedError(URL)
                raise OSError(URL)

        class Second(Response):
            async def iter_chunked(self, size):
                await first.wait()
                yield b"efgh"
                second.set()

        responses = {
            "bytes=0-0": Response(headers={"Content-Range": "bytes 0-0/8"}),
            "bytes=1-3": First(),
            "bytes=4-7": Second(),
            "bytes=2-3": Response(b"cd"),
            None: Response(b"abcdefgh", status=200, headers={"content-length": "8"}),
        }
        site = Mock()
        site.get.side_effect = lambda *args, **kwargs: responses[kwargs["headers"].get("Range")]
        volume = VolInfo("v", "无", False, VolumeType.SERIALIZED, 11, "示例卷", 3, 4.0)
        batch = BatchProgress("batch", {"task": volume})
        publish = batch.reporter("task")

        def report(*args):
            reports.append(args)
            publish(*args)
            assert batch.snapshot().summary.completed == 0

        await asyncio.wait_for(
            transfer.download_file_multipart(
                site, asyncio.Semaphore(2), None, URL, str(tmp_path), "v", callback=callback, progress_callback=status, report=report
            ),
            5,
        )
        assert (tmp_path / "v").read_bytes() == b"abcdefgh"
        assert batch.get_task("task").result is None
        batch.settle(VolumeResult(volume, VolumeState.COMPLETED, "task"))
        assert batch.finish(BatchState.SUCCEEDED).summary.completed == 1

    asyncio.run(exercise())
    assert reports[:4] == [("waiting", 0, None), ("downloading", 1, 8), ("downloading", 2, 8), ("downloading", 6, 8)]
    if fallback:
        assert reports[4:-1] == [("fallback", 0, None), ("waiting", 0, None), ("downloading", 0, 8), ("downloading", 8, 8)]
    else:
        assert reports[4:-1] == [("retrying", 6, 8), ("downloading", 8, 8), ("merging", 8, 8)]
    assert reports[-1] == ("publishing", 8, 8)
    assert not list(tmp_path.glob("*.downloading"))
    callback.assert_called_once_with()
    assert sum(call.kwargs["status"] == "completed" for call in status.call_args_list) == 1


@pytest.mark.parametrize("status,total", [(206, 4), (206, None), (200, 4), (200, None)])
def test_range(tmp_path, status, total):
    (tmp_path / "v.downloading").write_bytes(b"ab")
    site, callback, reports = Mock(), Mock(), []
    headers = {"Content-Range": f"bytes 2-3/{total or '*'}"} if status == 206 else ({"Content-Length": "4"} if total else {})
    site.get.return_value = Response(b"cd" if status == 206 else b"abcd", headers=headers, status=status)

    async def run():
        await transfer.download_file(
            site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", callback=callback, report=lambda *r: reports.append(r)
        )

    asyncio.run(run())
    assert site.get.call_args.kwargs["headers"]["Range"] == "bytes=2-"
    assert (tmp_path / "v").read_bytes() == b"abcd"
    assert reports[1:] == [("downloading", 2 if status == 206 else 0, total), ("downloading", 4, total), ("publishing", 4, total)]
    callback.assert_called_once_with()


@pytest.mark.parametrize(
    "cr,length,body",
    [
        (None, None, b"cd"),
        ("bytes 1-3/4", None, b"bcd"),
        ("bytes 2-1/2", None, b""),
        ("bytes 2-3/5", None, b"cd"),
        ("bytes 2-3/3", None, b"cd"),
        ("bytes 2-3/4 extra", None, b"cd"),
        ("bytes 2-3/4", "3", b"cd"),
        ("bytes 2-3/4", None, b"c"),
        ("bytes 2-3/4", None, b"cde"),
    ],
)
def test_invalid_range(tmp_path, cr, length, body):
    (tmp_path / "v.downloading").write_bytes(b"ab")
    site, callback, reports = Mock(), Mock(), []
    headers = {"Content-Range": cr} if cr else {}
    if length:
        headers["Content-Length"] = length
    site.get.return_value = Response(body, headers=headers)

    async def run():
        await transfer.download_file(
            site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", retry_times=0, callback=callback, report=lambda *r: reports.append(r)
        )

    with pytest.raises(transfer.ClientPayloadError):
        asyncio.run(run())
    assert not (tmp_path / "v").exists()
    assert (tmp_path / "v.downloading").read_bytes() in (b"ab", b"abc")
    assert "publishing" not in repr(reports)
    callback.assert_not_called()


@pytest.mark.parametrize("status", [204, 301, 302, 304, 307, 206, "302", None])
@pytest.mark.parametrize("mode", ["plain", "resume", "header", "content_range"])
def test_status_boundary(tmp_path, status, mode):
    site, callback = Mock(), Mock()
    if mode == "resume":
        (tmp_path / "v.downloading").write_bytes(b"ab")
    request = {"range": "bytes=0-"} if mode == "header" else {}
    headers = {"Content-Length": "4"}
    if mode == "content_range":
        headers["Content-Range"] = "bytes 0-3/4"
    response = Response(b"abcd", status=status, headers=headers)
    if status is None:
        del response.status
    site.get.return_value = response

    async def run():
        await transfer.download_file(site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", retry_times=0, headers=request, callback=callback)

    if mode == "plain" and status is None:
        asyncio.run(run())
        assert (tmp_path / "v").read_bytes() == b"abcd"
        callback.assert_called_once_with()
    else:
        with pytest.raises(transfer.ClientPayloadError):
            asyncio.run(run())
        assert not (tmp_path / "v").exists()
        callback.assert_not_called()
    site.get.assert_called_once()


@pytest.mark.parametrize("body", [b"book", b"a" * 150], ids=["short", "long"])
@pytest.mark.parametrize("mode", ["full", "ignored", "reject", "retry", "probe", "part"])
def test_gzip_loopback(tmp_path, monkeypatch, body, mode):
    """真实 aiohttp 回环，编码线长不等于写入长度。"""
    monkeypatch.setattr(transfer, "_HEAD_SEMAPHORE", None)
    wire = gzip.compress(body)
    assert len(wire) == 24
    requests, reports, callback = [], [], Mock()
    headers = {"accept-encoding": "gzip"}
    prefix = tmp_path / "v.downloading"
    if mode in ("ignored", "reject", "retry"):
        prefix.write_bytes(b"ab")

    async def handler(request):
        span = request.headers.get("Range")
        requests.append((span, request.headers.getall("Accept-Encoding")))
        if mode == "part" and span == "bytes=0-0":
            return web.Response(status=206, body=b"a", headers={"Content-Range": "bytes 0-0/24"})
        if mode == "probe" and span == "bytes=0-0":
            return web.Response(status=206, body=wire[:1], headers={"Content-Encoding": "gzip", "Content-Range": "bytes 0-0/24"})
        if span and (mode in ("part", "reject") or (mode == "retry" and len(requests) == 1)):
            start = 2 if span == "bytes=2-" else 0
            return web.Response(
                status=206, body=wire, headers={"Content-Encoding": "gzip", "Content-Range": f"bytes {start}-{start + 23}/{start + 24}"}
            )
        return web.Response(body=wire, headers={"Content-Encoding": "gzip"})

    async def run():
        app = web.Application()
        app.router.add_get("/book", handler)
        async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession(headers={"Accept-Encoding": "deflate"}) as session:
            download = transfer.download_file_multipart if mode in ("part", "probe") else transfer.download_file
            await download(
                session,
                asyncio.Semaphore(2),
                None,
                str(server.make_url("/book")),
                str(tmp_path),
                "v",
                retry_times=int(mode == "retry"),
                headers=headers,
                callback=callback,
                report=lambda *r: reports.append(r),
            )
            assert session.headers["Accept-Encoding"] == "deflate"

    if mode == "reject":
        with pytest.raises(aiohttp.ClientPayloadError):
            asyncio.run(run())
        assert not (tmp_path / "v").exists() and prefix.read_bytes() == b"ab"
        assert reports == [("waiting", 0, None)]
        callback.assert_not_called()
    else:
        asyncio.run(run())
        assert (tmp_path / "v").read_bytes() == body
        assert reports[-1] == ("publishing", len(body), None)
        assert ("downloading", 0, None) in reports
        if mode in ("probe", "part"):
            assert ("fallback", 0, None) in reports
        else:
            assert all(total is None for _, _, total in reports)
        assert not list(tmp_path.glob("*.downloading"))
        callback.assert_called_once_with()
    assert headers == {"accept-encoding": "gzip"}
    spans = {
        "full": [None],
        "ignored": ["bytes=2-"],
        "reject": ["bytes=2-"],
        "retry": ["bytes=2-", "bytes=2-"],
        "probe": ["bytes=0-0", None],
        "part": ["bytes=0-0", "bytes=0-23", None],
    }
    assert requests == [(span, ["identity"]) for span in spans[mode]]


def gz(body):
    return gzip.compress(body, mtime=0)


@pytest.mark.parametrize("fault", ["close", "remove", "both", "identity"])
@pytest.mark.parametrize("cancel", [True, False])
def test_cleanup_priority(tmp_path, monkeypatch, caplog, fault, cancel):
    """仅对本次下载文件注入清理故障，取消时仍保留一次重试余量。"""
    checkpoint = tmp_path / "v.downloading"
    if fault in ("close", "both"):
        checkpoint.write_bytes(b"ab")
    requests, reports, failures = [], [], []
    callback, status = Mock(), Mock()
    original_open, original_remove = aiofiles.threadpool.sync_open, os.remove
    release_io = threading.Event()

    async def run():
        loop = asyncio.get_running_loop()
        written, finished, deleting = asyncio.Event(), asyncio.Event(), asyncio.Event()
        target = None

        class Writer(io.BufferedWriter):
            def close(self):
                super().close()
                if fault != "remove" and "close" not in failures:
                    failures.append("close")
                    raise OSError(URL)

        def opened(path, *args, **kwargs):
            nonlocal target
            if Path(path).parent == tmp_path and target is None:
                target = path
                return Writer(io.FileIO(path, kwargs["mode"]))
            return original_open(path, *args, **kwargs)

        def remove(path, *args, **kwargs):
            if path == target and fault in ("remove", "both") and "remove" not in failures:
                failures.append("remove")
                if cancel and fault == "both":
                    loop.call_soon_threadsafe(deleting.set)
                    assert release_io.wait(5)
                raise PermissionError(URL)
            return original_remove(path, *args, **kwargs)

        async def handler(request):
            requests.append(request.headers.get("Range"))
            if len(requests) > 1:
                return web.Response(body=b"abcdefgh")
            encoded = fault != "identity"
            headers = {"Content-Encoding": "gzip"} if encoded else {}
            data = gz(b"abcdefgh") if encoded else b"abcdefgh"
            if not cancel:
                return web.Response(body=data[:13] if fault == "remove" else data, headers=headers)
            response = web.StreamResponse(headers=headers)
            await response.prepare(request)
            await response.write(data[:13] if encoded else data[:2])
            await asyncio.wait_for(finished.wait(), 10)
            return response

        def report(*args):
            reports.append(args)
            if args[1] == 2:
                written.set()

        app = web.Application()
        app.router.add_get("/book", handler)
        async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as session:
            with monkeypatch.context() as patch:
                patch.setattr(aiofiles.threadpool, "sync_open", opened)
                patch.setattr(os, "remove", remove)

                async def download():
                    try:
                        await transfer.download_file(
                            session,
                            asyncio.Semaphore(1),
                            None,
                            str(server.make_url("/book")),
                            str(tmp_path),
                            "v",
                            retry_times=int(cancel),
                            callback=callback,
                            report=report,
                            progress_callback=status,
                        )
                    except asyncio.CancelledError as exc:
                        # 3.9 跨 Task 等待时可能丢失消息，在下载返回边界检查首次取消。
                        assert exc.args == ("首次取消",)
                        raise

                task = asyncio.create_task(download())
                try:
                    if cancel:
                        await asyncio.wait_for(written.wait(), 4)
                        task.cancel("首次取消")
                        if fault == "both":
                            await asyncio.wait_for(deleting.wait(), 4)
                            task.cancel("再次取消")
                            checkpoint_loop = loop.create_future()
                            loop.call_soon(checkpoint_loop.set_result, None)
                            await checkpoint_loop
                            assert not task.done()
                            release_io.set()
                        with pytest.raises(asyncio.CancelledError):
                            await task
                    else:
                        with pytest.raises(OSError):
                            await task
                finally:
                    release_io.set()
                    finished.set()

    asyncio.run(run())
    assert failures == (["close", "remove"] if fault == "both" else ["remove" if fault == "remove" else "close"])
    assert requests == ["bytes=2-" if fault in ("close", "both") else None]
    assert not (tmp_path / "v").exists()
    if fault in ("close", "both"):
        assert checkpoint.read_bytes() == b"ab"
    if fault == "close":
        assert list(tmp_path.iterdir()) == [checkpoint]
    assert all(r[0] not in ("retrying", "publishing") for r in reports)
    assert not any(c.kwargs["status"] == "completed" for c in status.call_args_list)
    callback.assert_not_called()
    if cancel:
        assert "SENTINEL" not in caplog.text
        assert "清理" in caplog.text


@pytest.mark.parametrize("mode", ["retry", "reopen", "cancel", "identity", "preserve"])
def test_checkpoint_integrity(tmp_path, mode):
    """用已写入的进度放行后半段，不依赖具体暂存路径或线程时序。"""
    body = b"abcdefgh"
    damaged = gz(b"XXcdefgh")[:-8] + gz(body)[-8:]
    requests, callback = [], Mock()
    checkpoint = tmp_path / "v.downloading"
    if mode == "preserve":
        checkpoint.write_bytes(b"ab")

    async def run():
        written, release = asyncio.Event(), asyncio.Event()

        async def handler(request):
            span = request.headers.get("Range")
            requests.append(span)
            if len(requests) > 1:
                if span == "bytes=2-":
                    return web.Response(status=206, body=body[2:], headers={"Content-Range": "bytes 2-7/8"})
                return web.Response(body=body)
            headers = {"Content-Length": "8"} if mode == "identity" else {"Content-Length": str(len(damaged)), "Content-Encoding": "gzip"}
            response = web.StreamResponse(headers=headers)
            await response.prepare(request)
            await response.write(body[:2] if mode == "identity" else damaged[:13])
            await asyncio.wait_for(release.wait(), 5)
            if mode not in ("cancel", "identity"):
                await response.write(damaged[13:])
            return response

        def report(phase, completed, total):
            if phase == "downloading" and completed == 2:
                written.set()

        app = web.Application()
        app.router.add_get("/book", handler)
        async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as session:

            async def download(retries):
                await transfer.download_file(
                    session,
                    asyncio.Semaphore(1),
                    None,
                    str(server.make_url("/book")),
                    str(tmp_path),
                    "v",
                    retry_times=retries,
                    callback=callback,
                    report=report,
                )

            task = asyncio.create_task(download(int(mode == "retry")))
            try:
                await asyncio.wait_for(written.wait(), 4)
                if mode in ("cancel", "identity"):
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            finally:
                release.set()
            if mode == "retry":
                await task
            else:
                if mode not in ("cancel", "identity"):
                    with pytest.raises(aiohttp.ClientPayloadError):
                        await task
                callback.assert_not_called()
                before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
                await download(0)
                assert before == ({"v.downloading": b"ab"} if mode in ("identity", "preserve") else {})

    asyncio.run(run())
    assert (tmp_path / "v").read_bytes() == body
    assert requests == ["bytes=2-" if mode == "preserve" else None, "bytes=2-" if mode in ("identity", "preserve") else None]
    assert list(tmp_path.iterdir()) == [tmp_path / "v"]
    callback.assert_called_once_with()


@pytest.mark.parametrize(
    "wire,expected",
    [
        (gz(b"book")[:13], None),
        (gz(b"book")[:-1], None),
        (gz(b"ab") + gz(b"cd"), b"abcd"),
        (gz(b"ab") + gz(b"cd")[:-3], None),
        (gz(b"book") + b"junk", None),
        (gz(b"a" * 200000), b"a" * 200000),
        (b"", None),
    ],
    ids=["short", "trailer", "members", "broken-second", "tail", "large", "empty"],
)
def test_gzip_integrity(tmp_path, wire, expected):
    callback, requests = Mock(), []

    async def handler(request):
        requests.append(request.headers.get("Range"))
        return web.Response(body=wire, headers={"Content-Encoding": "gzip"})

    async def run():
        app = web.Application()
        app.router.add_get("/book", handler)
        async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as session:
            await transfer.download_file(
                session, asyncio.Semaphore(1), None, str(server.make_url("/book")), str(tmp_path), "v", retry_times=0, callback=callback
            )

    if expected is None:
        with pytest.raises(aiohttp.ClientPayloadError):
            asyncio.run(run())
        callback.assert_not_called()
        assert not list(tmp_path.iterdir())
    else:
        asyncio.run(run())
        assert (tmp_path / "v").read_bytes() == expected
        assert list(tmp_path.iterdir()) == [tmp_path / "v"]
        callback.assert_called_once_with()
    assert requests == [None]


@pytest.mark.parametrize("encoding", ["br", "zstd", "deflate", "gzip, gzip", "unknown"])
def test_unverified_encoding(tmp_path, encoding):
    site, callback = Mock(), Mock()
    site.get.return_value = Response(b"raw", status=200, headers={"Content-Encoding": encoding})

    async def run():
        await transfer.download_file(site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", retry_times=0, callback=callback)

    with pytest.raises(aiohttp.ClientPayloadError):
        asyncio.run(run())
    assert not list(tmp_path.iterdir())
    callback.assert_not_called()


@pytest.mark.parametrize("body", [b"abc", b"abcde"])
def test_identity_length(tmp_path, body):
    site, callback = Mock(), Mock()
    site.get.return_value = Response(body, status=200, headers={"Content-Length": "4", "Content-Encoding": "identity"})

    async def run():
        await transfer.download_file(site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", retry_times=0, callback=callback)

    with pytest.raises(aiohttp.ClientPayloadError):
        asyncio.run(run())
    assert not (tmp_path / "v").exists()
    callback.assert_not_called()


@pytest.mark.parametrize("partial", [False, True])
def test_retry_unknown(tmp_path, monkeypatch, partial):
    monkeypatch.setattr(transfer.asyncio, "sleep", AsyncMock())
    (tmp_path / "v.downloading").write_bytes(b"ab")
    site, callback, reports = Mock(), Mock(), []
    if partial:
        site.get.side_effect = [
            Response(b"c", OSError(URL), headers={"Content-Range": "bytes 2-3/4"}),
            Response(b"d", headers={"Content-Range": "bytes 3-3/*"}),
        ]
    else:
        site.get.side_effect = [Response(OSError(URL), status=200, headers={"Content-Length": "4"}), Response(b"abcd", status=200)]

    async def run():
        await transfer.download_file(
            site, asyncio.Semaphore(1), None, URL, str(tmp_path), "v", callback=callback, report=lambda *r: reports.append(r)
        )

    asyncio.run(run())
    assert [c.kwargs["headers"].get("Range") for c in site.get.call_args_list] == ["bytes=2-", "bytes=3-" if partial else None]
    offset = 3 if partial else 0
    assert reports[1:-4] == ([("downloading", 2, 4), ("downloading", 3, 4)] if partial else [("downloading", 0, 4)])
    assert reports[-4:] == [("retrying", offset, 4), ("downloading", offset, None), ("downloading", 4, None), ("publishing", 4, None)]
    assert (tmp_path / "v").read_bytes() == b"abcd"
    callback.assert_called_once_with()


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("operation", ["open", "write", "close"])
def test_io_barrier(tmp_path, monkeypatch, cancel, operation):
    monkeypatch.setattr(transfer, "determine_chunk_size", lambda **kwargs: 4)
    monkeypatch.setattr(transfer, "_HEAD_SEMAPHORE", None)
    original = aiofiles.threadpool.sync_open
    release, handles, reports = threading.Event(), [], []
    site, callback = Mock(), Mock()

    async def run():
        loop = asyncio.get_running_loop()
        entered, stopping, fallback = asyncio.Event(), asyncio.Event(), asyncio.Event()

        def barrier(stage):
            if operation == stage:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5)

        class Writer(io.BufferedWriter):
            def write(self, data):
                barrier("write")
                return super().write(data)

            def close(self):
                barrier("close")
                super().close()

        def blocked(path, *args, **kwargs):
            if str(path).endswith(".mp.002.downloading"):
                barrier("open")
                handles.append(Writer(io.FileIO(path, "wb")))
                return handles[-1]
            return original(path, *args, **kwargs)

        monkeypatch.setattr(aiofiles.threadpool, "sync_open", blocked)

        class First(Response):
            async def iter_chunked(self, size):
                yield b"a"
                await entered.wait()
                stopping.set()
                if cancel:
                    await asyncio.Event().wait()
                raise transfer.RangeNotSupportedError(URL)

        responses = {
            "bytes=0-0": Response(headers={"Content-Range": "bytes 0-0/8"}),
            "bytes=0-3": First(),
            "bytes=4-7": Response(b"efgh"),
            None: Response(b"abcdefgh", status=200),
        }
        site.get.side_effect = lambda *args, **kwargs: responses[kwargs["headers"].get("Range")]

        def report(*args):
            reports.append(args)
            if args[0] == "fallback":
                fallback.set()
                assert release.is_set() and handles[0].closed

        task = asyncio.create_task(
            transfer.download_file_multipart(site, asyncio.Semaphore(2), None, URL, str(tmp_path), "v", callback=callback, report=report)
        )
        try:
            await asyncio.wait_for(stopping.wait(), 3)
            if cancel:
                task.cancel()
            signal = asyncio.create_task(fallback.wait())
            done, _ = await asyncio.wait([task, signal], timeout=0.15, return_when=asyncio.FIRST_COMPLETED)
            signal.cancel()
            assert not done and not fallback.is_set()
            assert (tmp_path / "v.mp.001.downloading").exists() and not (tmp_path / "v").exists()
            callback.assert_not_called()
        finally:
            release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
        assert len(handles) == 1 and handles[0].closed

    try:
        asyncio.run(run())
    finally:
        for handle in handles:
            if not handle.closed:
                handle.close()
    if cancel:
        callback.assert_not_called()
        assert not (tmp_path / "v").exists()
    else:
        assert (tmp_path / "v").read_bytes() == b"abcdefgh"
        assert not list(tmp_path.glob("*.downloading"))
        assert reports[reports.index(("fallback", 0, None)) + 1 :] == [
            ("waiting", 0, None),
            ("downloading", 0, None),
            ("downloading", 8, None),
            ("publishing", 8, None),
        ]
        callback.assert_called_once_with()
