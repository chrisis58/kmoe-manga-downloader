"""1.6 同一组字节样本走新传输，旧版只保留的断点不能误合并或删除。"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientResponseError

from kmdr.engine._downloads.planning import format_filename, readable_safe_filename
from kmdr.engine._transfer import files as transfer
from kmdr.engine._transfer.request import FileRequest
from kmdr.engine.errors import BusinessError
from kmdr.kmoe.client import DownloadSource
from tests.offline_support import COOKIE, SITE, MockSite, mock_response

SAMPLES = Path(__file__).parents[1] / "baseline" / "fixtures" / "download"
URL = f"{SITE}/volume.epub"


def response(data=b"", *, status=206, **headers):
    result = mock_response(data, headers=headers)
    result.status = status
    return result


def sample(path, suffix, name):
    path = Path(str(path) + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((SAMPLES / name).read_bytes())
    return path


@pytest.fixture
def target(tmp_path):
    book = "书:样本/A"
    path = tmp_path / readable_safe_filename(book) / format_filename(book, "卷?1", "epub")
    assert path == tmp_path / "书：样本／A" / "[Kmoe][书：样本／A][卷？1].epub"
    return path


def download(site, target, **kwargs):
    async def exercise():
        confirmed, callback = Mock(), Mock()
        source = DownloadSource(URL, cookies=COOKIE)
        request = FileRequest(site, asyncio.Semaphore(1), source, credential_origin=SITE, confirm_usage=confirmed)
        result = await transfer.download_file(request, str(target), retry_times=0, callback=callback, **kwargs)
        assert result == ()
        callback.assert_called_once_with()
        confirmed.assert_called_once_with()
        assert all(options["cookies"] == COOKIE for _, options in site.requests)

    asyncio.run(exercise())


def test_matching_parts_merge_in_order_without_touching_legacy_files(target, tmp_path, monkeypatch):
    first = sample(target, ".mp.001.downloading", "part-first.bin")
    second = sample(target, ".mp.002.downloading", "part-second-prefix.bin")
    merge = sample(target, ".mp.downloading", "stale-merge.bin")
    old = tmp_path / "书_样本_A" / "[Kmoe][书_样本_A][卷_1].epub"
    preserved = [
        sample(target, ".001.downloading", "older-part.bin"),
        sample(old, "", "completed.bin"),
        sample(target, ".downloading", "single-prefix.bin"),
    ]
    originals = {path: path.read_bytes() for path in preserved}
    monkeypatch.setattr(transfer, "determine_chunk_size", lambda file_size: 4)
    site = MockSite(
        {
            (URL, "bytes=0-0"): response(**{"Content-Range": "bytes 0-0/8"}),
            (URL, "bytes=6-7"): response(b"gh", **{"Content-Range": "bytes 6-7/8"}),
        }
    )
    download(site, target, multipart=True)
    assert [options["headers"]["Range"] for _, options in site.requests] == ["bytes=0-0", "bytes=6-7"]
    assert target.read_bytes() == b"abcdefgh"
    assert not any(path.exists() for path in (first, second, merge))
    assert {path: path.read_bytes() for path in preserved} == originals


@pytest.mark.parametrize("resumable,fallback", [(True, False), (False, False), (True, True)])
def test_single_resume_policy(target, resumable, fallback):
    temp = sample(target, ".downloading", "single-prefix.bin")
    data = (SAMPLES / "body.bin").read_bytes()
    prefix = temp.read_bytes() if resumable and not fallback else b""
    offset = len(prefix)
    span = f"bytes={offset}-" if offset else None
    headers = {"Content-Range": f"bytes {offset}-{len(data) - 1}/{len(data)}"} if offset else {}
    site = MockSite({(URL, span): response(data[offset:], status=206 if offset else 200, **headers), (URL, "bytes=0-0"): response(status=200)})
    download(site, target, multipart=fallback, resumable=resumable)
    assert [options["headers"].get("Range") for _, options in site.requests] == (["bytes=0-0"] if fallback else []) + [span]
    assert target.read_bytes() == prefix + data[offset:] and not temp.exists()


@pytest.mark.parametrize("code,calls", [(403, 1), (404, 1), (429, 3), (503, 3)])
def test_probe_uses_site_budget_no_fallback_on_error(target, monkeypatch, code, calls):
    failed = response(status=code)
    failed.raise_for_status.side_effect = ClientResponseError(Mock(), (), status=code)
    site = MockSite({(URL, "bytes=0-0"): failed})
    delay = AsyncMock()
    monkeypatch.setattr(transfer.asyncio, "sleep", delay)
    with pytest.raises(ClientResponseError) as caught:
        download(site, target, multipart=True)
    assert caught.value.status == code and len(site.requests) == calls
    assert [call.args[0] for call in delay.await_args_list] == [1, 2][: calls - 1]
    assert not target.exists()


@pytest.mark.parametrize("size,expected", [(12, 12), (13, 10), (21, 10.5), (22, 10), (1100, 11)])
def test_existing_chunk_boundaries(size, expected):
    assert transfer.determine_chunk_size(size * 1024**2) == expected * 1024**2


@pytest.mark.parametrize(
    "other,same",
    [
        ("https://mock.kmdr.invalid:443", True),
        ("https://mock.kmdr.invalid:444", False),
        ("http://mock.kmdr.invalid:443", False),
        ("https://mock.kmdr.invalid.evil.invalid", False),
        ("https://mock.kmdr.invalid.", False),
    ],
)
def test_file_hops_recheck_actual_origin(other, same):
    middle = other.replace(":443", "") if same else other
    site = MockSite(
        {
            URL: response(status=302, Location=other + "/hop"),
            middle + "/hop": response(status=307, Location=SITE + "/end"),
            SITE + "/end": response(status=200),
        }
    )

    async def exercise():
        source = DownloadSource(URL, headers={"Authorization": "fixture", "Cookie": "fixture", "Host": "bad"}, cookies=COOKIE)
        request = FileRequest(site, asyncio.Semaphore(1), source, credential_origin=SITE)
        async with request.open():
            pass

    asyncio.run(exercise())
    assert [options["cookies"] for _, options in site.requests] == [COOKIE, COOKIE if same else None, COOKIE if same else None]
    assert all(options["headers"] == {"Accept-Encoding": "identity"} and options["allow_redirects"] is False for _, options in site.requests)


@pytest.mark.parametrize(
    "location", ["https://user:pw@mock.kmdr.invalid/", "https://mock.kmdr.invalid:0/", "//bad\\@mock.kmdr.invalid/", "file:///x"]
)
def test_never_follow_ambiguous_or_embedded_auth(location):
    site = MockSite({URL: response(status=302, Location=location)})

    async def exercise():
        request = FileRequest(site, asyncio.Semaphore(1), DownloadSource(URL, cookies=COOKIE), credential_origin=SITE)
        with pytest.raises(ValueError):
            async with request.open():
                pytest.fail("不能使用该响应")

    asyncio.run(exercise())
    assert len(site.requests) == 1


def test_login_redirect_only_invalidates_authenticated_origin():
    site = MockSite({URL: response(status=302, Location="/login.php")})

    async def exercise():
        request = FileRequest(site, asyncio.Semaphore(1), DownloadSource(URL, cookies=COOKIE), credential_origin=SITE)
        with pytest.raises(BusinessError) as caught:
            async with request.open():
                pytest.fail("不能下载登录页")
        assert caught.value.code == 21

    asyncio.run(exercise())


def test_second_part_spawn_failure_drains_first_and_closes_coroutine(monkeypatch, target):
    original = asyncio.create_task
    created, rejected = [], []

    def launch(coro):
        if getattr(coro, "__name__", None) == "_part":
            if created:
                rejected.append(coro)
                raise RuntimeError("启动第二片失败")
            created.append(original(coro))
            return created[0]
        return original(coro)

    monkeypatch.setattr(transfer, "determine_chunk_size", lambda file_size: 4)
    monkeypatch.setattr(transfer.asyncio, "create_task", launch)
    site = MockSite({(URL, "bytes=0-0"): response(**{"Content-Range": "bytes 0-0/8"})})
    with pytest.raises(RuntimeError, match="启动第二片失败"):
        download(site, target, multipart=True)
    assert len(rejected) == len(created) == 1
    assert rejected[0].cr_frame is None and created[0].cancelled()
    assert len(site.requests) == 1 and not list(target.parent.iterdir())
