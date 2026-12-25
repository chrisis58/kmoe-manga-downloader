"""独立解释器入口，不能使用已经加载 Rich 的全量收集进程。"""

import asyncio
import os
import sys
from pathlib import Path

import pytest


def test_engine_without_terminal(monkeypatch, capsys):
    root = Path(os.environ["KMDR_OFFLINE_ROOT"])
    assert Path.home() == root / "home" and "kmdr" not in sys.modules
    forbidden = ("rich", "kmdr.main", "kmdr.frontend", "kmdr.core", "kmdr.module")
    assert not any(key.startswith(forbidden) for key in sys.modules)

    class BlockTerminal:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname.startswith(forbidden):
                pytest.fail(f"业务调用不应加载 {fullname}")

    monkeypatch.setattr(sys, "meta_path", [BlockTerminal, *sys.meta_path])
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("业务调用不能要求终端输入"))
    from examples.engine_preview import api, preview

    from .station import station

    async def run():
        async with station() as (url, mock), api.KmdrEngine(num_workers=2, queue_size=2) as engine:
            configured = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(url))
            assert not configured.warnings
            login = await engine.get(api.DefaultAuthenticator).authenticate(api.AuthRequest("one", "demo-input"))
            for key in ("2", "1"):
                view, warnings = await preview(engine, "示例", "1", frozenset([key]))
                assert [item.id for item in view.selected] == [key] and view.pending == view.selected
                assert not warnings and view.check.available_mb == 100
            assert mock.forms == ["one"] and mock.calls.count(("/my.php", "one")) == 3
            assert mock.calls.count(("/data_book.php", None)) == 2 and not mock.busy.is_set()
            assert not list(Path.cwd().iterdir())
            details = await engine.get(api.DefaultLister).list(api.ListRequest("/c/1.htm"))
            direct, refer = engine.get(api.DirectDownloader), engine.get(api.ReferViaDownloader)
            options = api.DownloadOptions(disable_multi_part=True, retry=0)

            async def submit(strategy, *keys):
                plan = await strategy.plan(login.account, details, api.VolumeSelection(ids=keys), options)
                return (await strategy.submit(plan)).batch_id

            with pytest.raises(api.CapacityError):
                await submit(direct, "1", "2", "3")
            mock.release.clear()
            try:
                first = await submit(direct, "1")
                await asyncio.wait_for(mock.busy.wait(), 3)
                second = await submit(refer, "2")
                watching = asyncio.Event()

                async def observe():
                    async for snapshot in direct.watch(second):
                        assert snapshot.batch_id == second
                        watching.set()

                observer, waiter = asyncio.create_task(observe()), asyncio.create_task(refer.wait(first))
                await watching.wait()
                for task in (observer, waiter):
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                assert refer.get_batch(first).result is direct.get_batch(second).result is None
                await refer.cancel_batch(first)
                assert (await direct.wait(first)).summary.cancelled == 1
            finally:
                mock.release.set()
            assert (await direct.wait(second)).summary.completed == 1
            mock.invalid.add("one")
            failure = await refer.wait(await submit(direct, "3"))
            assert failure.first_failure.code == 21 and "demo-input" not in repr(failure)
        async with api.KmdrEngine() as restarted:
            with pytest.raises(api.RecordUnavailableError):
                restarted.get(api.DirectDownloader).get_batch(second)

    asyncio.run(asyncio.wait_for(run(), 15))
    assert capsys.readouterr() == ("", "")
