"""1.4：本文件固定旧批次行为，不是阶段 7 的终态要求。"""

import asyncio
import importlib
import json
import traceback
from unittest.mock import Mock

import pytest

from tests.offline_support import SITE, MockSite


@pytest.mark.parametrize("when", ["in-transfer", "before-progress"])
def test_legacy_volume_failure_does_not_stop_sibling(download_sample, monkeypatch, tmp_path, when):
    from kmdr.core import console
    from kmdr.module.downloader import base

    refer = importlib.import_module("kmdr.module.downloader.ReferViaDownloader")
    s = download_sample
    failed, sibling = s.volume(1, 1), s.volume(2, 1)
    failed_url = f"{SITE}/failed.epub"
    sibling_url = f"{SITE}/sibling.epub"
    original = OSError(f"fixture-original-{when}-v01")
    diagnose = Mock()
    monkeypatch.setattr(base, "exception", diagnose)
    actual_format = refer.format_filename

    async def exercise():
        failure_started = asyncio.Event()

        def raise_original():
            failure_started.set()
            raise original

        def fail_format(book, volume, extension):
            if volume == failed.name:
                raise_original()
            return actual_format(book, volume, extension)

        async def sibling_bytes(_size):
            await asyncio.wait_for(failure_started.wait(), timeout=2)
            yield b"sibling-after-failure"

        sibling_response = s.response()
        sibling_response.content.iter_chunked = sibling_bytes
        transfer_failure = s.response()
        transfer_failure.raise_for_status.side_effect = raise_original
        routes = {s.source(sibling): s.response(text=json.dumps({"code": 200, "url": sibling_url})), sibling_url: sibling_response}
        if when == "before-progress":
            monkeypatch.setattr(refer, "format_filename", fail_format)
        else:
            routes[s.source(failed)] = s.response(text=json.dumps({"code": 200, "url": failed_url}))
            routes[failed_url] = transfer_failure
        site = MockSite(routes)
        app = refer.ReferViaDownloader(dest=str(tmp_path), retry=0, num_workers=2)
        app._session = site
        await app.download(s.cred(10), s.book, [failed, sibling])
        console._flush_emit()
        lines = [json.loads(line) for line in console._console.file.getvalue().splitlines()]
        reported_failed = int(when == "in-transfer")
        assert lines[-1] == {
            "type": "result",
            "code": 0,
            "msg": "success",
            "data": {"book": s.book.name, "total": 2, "completed": 1, "failed": reported_failed, "skipped": 0},
        }
        assert [line["status"] for line in lines[:-1] if line["volume"] == failed.name] == (["downloading", "failed"] if reported_failed else [])
        requests = [request[0] for request in site.requests]
        assert (s.source(failed) in requests) == bool(reported_failed)
        assert (tmp_path / "样本书" / "[Kmoe][样本书][卷2].epub").read_bytes() == b"sibling-after-failure"
        assert not (tmp_path / "样本书" / "[Kmoe][样本书][卷1].epub").exists()
        diagnose.assert_called_once_with(original)
        frames = traceback.extract_tb(original.__traceback__)
        assert any(frame.name == "_download" and frame.filename.endswith("ReferViaDownloader.py") for frame in frames)
        assert frames[-1].name == "raise_original"

    asyncio.run(exercise())
