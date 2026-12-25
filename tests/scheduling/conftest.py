"""只替换单卷执行，保留真实作用域、规划、任务管理和结果读取。"""

import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from kmdr import engine as api
from kmdr.engine._downloads.planning import PlannedDownloader, format_filename
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and tmp_path.is_relative_to(root)
    assert root.name == os.environ["KMDR_TEST_LOCK_ID"]
    config = tmp_path / ".kmdr"
    monkeypatch.setattr(_exclusive, "_config_path", lambda: config)
    data = json.loads((Path(__file__).parents[1] / "baseline/fixtures/config/pool.utf-8.bin").read_bytes())
    data["cred_pool"][0]["user_quota"]["update_at"] = time.time()
    config.write_bytes(json.dumps(data).encode("ascii"))

    @asynccontextmanager
    async def open_scope(run=None, *, num_workers=1, **limits):
        calls = []

        @api.component
        class First(PlannedDownloader):
            strategy = "first"

            async def _download_volume(self, task, context):
                calls.append((self.strategy, task.volume.id, task.options.retry))
                if run is not None:
                    await run(task, context)
                return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

        @api.component
        class Second(First):
            strategy = "second"

        async with api.KmdrEngine(num_workers=num_workers, **limits) as engine:
            first = engine.get(First)
            second = engine.get(Second)
            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            book = BookInfo("book", "测试书", "/c/book.htm", "匿名", "", "")

            async def plan(keys, *, via=first, retry=0, names=None, size=32.0):
                volumes = tuple(VolInfo(key, "", False, VolumeType.VOLUME, i + 1, names[i] if names else key, 2, size) for i, key in enumerate(keys))
                options = api.DownloadOptions(dest=str(tmp_path), format="epub", retry=retry)
                return await via.plan(auth.account, api.BookDetails(book, volumes), api.VolumeSelection(), options)

            def target(key):
                return tmp_path / book.name / format_filename(book.name, key, "epub")

            yield SimpleNamespace(engine=engine, first=first, second=second, plan=plan, target=target, calls=calls, account=auth.account)

    return open_scope
