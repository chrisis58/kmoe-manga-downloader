"""1.6：相同下载样本区分现行布局、可续传文件和只保留的旧布局。"""

import asyncio
import importlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest
from rich.progress import Progress

from tests.offline_support import COOKIE, SITE, MockSite, mock_response

FIXTURES = Path(__file__).with_name("fixtures") / "download"
BOOK = "书:样本/A"
VOLUME = "卷?1"
DEST = "书：样本／A"
FILENAME = "[Kmoe][书：样本／A][卷？1].epub"
OLD_DEST = "书_样本_A"
OLD_FILENAME = "[Kmoe][书_样本_A][卷_1].epub"
URL = f"{SITE}/volume.epub"


def fill(dest, name, suffix, sample):
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / (name + suffix)
    target.write_bytes((FIXTURES / sample).read_bytes())
    return target


@pytest.fixture
def layout_sample(download_sample):
    s = download_sample
    s.book = replace(s.book, name=BOOK)
    s.vol = replace(s.volume(1, 2), name=VOLUME)
    return s


@pytest.mark.parametrize("method", ["refer", "direct"])
@pytest.mark.parametrize("multipart", [True, False])
def test_existing_target_does_not_fetch_probe_or_callback(layout_sample, tmp_path, method, multipart):
    from kmdr.module.downloader.DirectDownloader import DirectDownloader
    from kmdr.module.downloader.ReferViaDownloader import ReferViaDownloader

    s = layout_sample
    target = fill(tmp_path / DEST, FILENAME, "", "completed.bin")
    temporary = fill(tmp_path / DEST, FILENAME, ".downloading", "single-prefix.bin")
    # 不调用任何真实命令或网络。
    site, callback, deduction, progress = MockSite({}), Mock(), Mock(), Mock()

    async def exercise():
        kind = DirectDownloader if method == "direct" else ReferViaDownloader
        app = kind(dest=str(tmp_path), disable_multi_part=not multipart, try_multi_part=multipart)
        app._session = site
        app._callback = callback
        await app._download(s.cred(20), s.book, s.vol, quota_deduct_callback=deduction, progress_callback=progress)

    asyncio.run(exercise())
    assert target.read_bytes() == (FIXTURES / "completed.bin").read_bytes()
    assert temporary.read_bytes() == (FIXTURES / "single-prefix.bin").read_bytes()
    assert not site.requests
    callback.assert_not_called()
    progress.assert_called_once_with(status="skipped")
    # Refer 把计量通知绑定在供应者上；未调用供应者就没有取链计量。
    if method == "direct":
        deduction.assert_called_once_with(False)
    else:
        deduction.assert_not_called()


@pytest.mark.parametrize("strategy", ["refer-ordinary", "refer-vip", "direct-single", "direct-fallback"])
def test_single_stream_resume_policy(layout_sample, tmp_path, strategy):
    from kmdr.core.structure import QuotaInfo
    from kmdr.module.downloader.DirectDownloader import DirectDownloader
    from kmdr.module.downloader.ReferViaDownloader import ReferViaDownloader

    s = layout_sample
    prefix, whole = [(FIXTURES / name).read_bytes() for name in ("single-prefix.bin", "body.bin")]
    temporary = fill(tmp_path / DEST, FILENAME, ".downloading", "single-prefix.bin")
    old_name = fill(tmp_path / OLD_DEST, OLD_FILENAME, "", "completed.bin")
    refer = strategy.startswith("refer")
    vip = strategy == "refer-vip"
    fallback = strategy == "direct-fallback"
    resume = vip or strategy == "direct-single"
    url = URL if refer else "/dl/123/01/1/2/0/"
    position = f"bytes={len(prefix)}-" if resume else None
    routes = {(url, position): s.response(whole[len(prefix) :] if resume else whole)}
    if refer:
        routes[s.source(s.vol)] = s.response(text=json.dumps({"code": 200, "url": url}))
    if fallback:
        routes[(url, "bytes=0-0")] = s.response(whole)  # 缺 Content-Range，触发旧单流回退。
    site, callback = MockSite(routes), Mock()

    async def exercise():
        kind = ReferViaDownloader if refer else DirectDownloader
        # 刻意同时给出 try 和 disable，实际单流优先。
        app = kind(dest=str(tmp_path), disable_multi_part=not fallback, try_multi_part=True, retry=0)
        app._session = site
        app._callback = callback
        cred = s.cred(20, vip_quota=QuotaInfo(1, 30, 0) if vip else None)
        await app._download(cred, s.book, s.vol)

    asyncio.run(exercise())
    expected = ([s.source(s.vol)] if refer else []) + ([url] if fallback else []) + [url]
    assert [key for key, _ in site.requests] == expected
    assert (site.requests[-1][1]["headers"] or {}).get("Range") == position
    assert (tmp_path / DEST / FILENAME).read_bytes() == (prefix + whole[len(prefix) :] if resume else whole)
    assert not temporary.exists()
    assert old_name.read_bytes() == (FIXTURES / "completed.bin").read_bytes()
    callback.assert_called_once_with(s.book, s.vol)


def test_current_parts_resume_and_merge_leave_earlier_parts_intact(layout_sample, monkeypatch, tmp_path):
    from kmdr.module.downloader import download_utils as transfer

    s = layout_sample
    dest = tmp_path / DEST
    current_first = fill(dest, FILENAME, ".mp.001.downloading", "part-first.bin")
    current_second = fill(dest, FILENAME, ".mp.002.downloading", "part-second-prefix.bin")
    merge_temp = fill(dest, FILENAME, ".mp.downloading", "stale-merge.bin")
    old_part = fill(dest, FILENAME, ".001.downloading", "older-part.bin")
    old_name = fill(tmp_path / OLD_DEST, OLD_FILENAME, "", "completed.bin")
    single = fill(dest, FILENAME, ".downloading", "single-prefix.bin")
    site = MockSite(
        {
            (URL, "bytes=0-0"): s.response(headers={"Content-Range": "bytes 0-0/8"}),
            (URL, "bytes=6-7"): s.response(b"gh"),
        }
    )
    supplier, deduct, callback, progress = Mock(return_value=URL), Mock(), Mock(), Mock()
    original_merge = Mock(wraps=transfer._sync_merge_parts)
    monkeypatch.setattr(transfer, "_sync_merge_parts", original_merge)
    monkeypatch.setattr(transfer, "determine_chunk_size", lambda **kwargs: 4)  # 让八字节样本产生两个分片。
    monkeypatch.setattr(transfer, "_HEAD_SEMAPHORE", None)

    async def exercise():
        await transfer.download_file_multipart(
            site,
            asyncio.Semaphore(2),
            Progress(disable=True),
            supplier,
            str(dest),
            FILENAME,
            retry_times=0,
            cookies=COOKIE,
            callback=callback,
            quota_deduct_callback=deduct,
            progress_callback=progress,
        )

    asyncio.run(exercise())
    assert [kwargs["headers"]["Range"] for _, kwargs in site.requests] == ["bytes=0-0", "bytes=6-7"]
    assert all(kwargs["cookies"] == COOKIE for _, kwargs in site.requests)
    supplier.assert_called_once()
    deduct.assert_called_once_with(True)
    callback.assert_called_once_with()
    args = original_merge.call_args.args
    assert list(map(Path, args[0])) == [current_first, current_second] and Path(args[1]) == merge_temp
    assert (dest / FILENAME).read_bytes() == b"abcdefgh"
    assert not any(path.exists() for path in (current_first, current_second, merge_temp))
    for target, sample in ((old_part, "older-part.bin"), (old_name, "completed.bin"), (single, "single-prefix.bin")):
        assert target.read_bytes() == (FIXTURES / sample).read_bytes()


def test_real_earlier_name_or_split_layout(monkeypatch, tmp_path):
    revision = os.environ["KMDR_BASELINE_REVISION"]
    # 老包的 __init__ 会加载无关的 Refer 缓存与弃用装饰器。
    # 只替换装饰器边界；命名、探测、写盘、校验和合并均运行真实旧代码。
    if revision in {"v1.2.0", "v1.2.5"}:
        async_lru = ModuleType("async_lru")
        async_lru.alru_cache = lambda **_: lambda method: method
        monkeypatch.setitem(sys.modules, "async_lru", async_lru)
    if revision == "v1.2.0":
        deprecation = ModuleType("deprecation")
        deprecation.deprecated = lambda **_: lambda method: method
        monkeypatch.setitem(sys.modules, "deprecation", deprecation)
        util = importlib.import_module("kmdr.module.downloader.utils")
        assert util.safe_filename(BOOK) == OLD_DEST
        assert util.safe_filename(f"[Kmoe][{BOOK}][{VOLUME}].epub") == OLD_FILENAME
        return
    if revision == "b91410c":
        from kmdr.module.downloader import download_utils as util

        assert util.readable_safe_filename(BOOK) == DEST
        assert util.format_filename(BOOK, VOLUME, "epub") == FILENAME
        return

    assert revision == "v1.2.5"
    from kmdr.module.downloader import download_utils as transfer

    assert transfer.readable_safe_filename(BOOK) == DEST
    dest = tmp_path / DEST
    historical = fill(dest, FILENAME, ".001.downloading", "older-part.bin")
    modern = fill(dest, FILENAME, ".mp.001.downloading", "part-first.bin")
    site = MockSite({("HEAD", URL): mock_response(headers={"Content-Length": "8"}), (URL, "bytes=3-7"): mock_response(b"DEFGH")})

    async def exercise():
        await transfer.download_file_multipart(site, asyncio.Semaphore(1), Progress(disable=True), URL, str(dest), FILENAME, retry_times=0)

    asyncio.run(exercise())
    assert [key for key, _ in site.requests] == [("HEAD", URL), URL]
    assert site.requests[-1][1]["headers"]["Range"] == "bytes=3-7"
    assert (dest / FILENAME).read_bytes() == b"OLDDEFGH"
    assert not historical.exists()
    assert modern.read_bytes() == (FIXTURES / "part-first.bin").read_bytes()
