"""贯通首次规划、池预览与调度；仅以模拟站点替代实际单卷传输。"""

import asyncio
import json
import logging
import time
from dataclasses import asdict

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.pool import CredentialPool
from kmdr.engine._config.store import ConfigStore
from kmdr.engine._site import connection as _connection
from kmdr.engine._transfer import files
from kmdr.kmoe.client import DownloadSource
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

SAVED = "http://fixture:fixture-secret-saved@proxy.invalid:8118"
OVERRIDE = "http://fixture:fixture-secret-explicit@proxy.invalid:8118"
BOOK = BookInfo("101", "设置测试", "https://kxx.moe/c/101.htm", "作者", "", "")
DETAILS = api.BookDetails(BOOK, tuple(VolInfo(str(i), "", False, VolumeType.VOLUME, i, f"卷{i}", 1, 1.0) for i in range(1, 5)))


@pytest.mark.parametrize("override,expected", [(None, 3), (1, 1)])
@pytest.mark.parametrize("saved,explicit", [(SAVED, None), (SAVED, OVERRIDE), (None, None)])
def test_concurrent_first_plans_and_first_submission_share_effective_settings(
    isolated_target, monkeypatch, caplog, override, expected, saved, explicit
):
    caplog.set_level(logging.DEBUG)
    options = {"num_workers": 3, "retry": 0, "dest": str(isolated_target.parent)}
    if saved:
        options["proxy"] = saved
    quota = {"total": 30.0, "used": 0.0, "reset_day": 1, "update_at": time.time()}
    member = {"username": "fixture", "cookies": {"token": "fixture-test"}, "level": 1, "user_quota": quota}
    data = {"username": member["username"], "cookie": member["cookies"], "cred_pool": [member], "option": options}
    isolated_target.write_text(json.dumps(data), encoding="ascii")
    before = isolated_target.read_bytes()
    number, preview, constructor = ConfigStore.download_number, CredentialPool.preview_for_plan, _connection.ClientSession
    numbers, previews, sessions, probes, sources, transfers = [], [], {}, [], [], []

    def observe_number(config, key, default):
        numbers.append(key)
        return number(config, key, default)

    async def observe_preview(pool, account, context, connection, num_workers, per_cred_ratio):
        previews.append((num_workers, connection.proxy))
        return await preview(pool, account, context, connection, num_workers, per_cred_ratio)

    def session(**kwargs):
        result = constructor(**kwargs)
        sessions[result] = kwargs["proxy"]
        return result

    async def probe(client, *args, **kwargs):
        probes.append(sessions[client._session])
        return str(client._base)

    async def source(client, book, volume, *, on_response, **kwargs):
        sources.append(sessions[client._session])
        on_response()
        return DownloadSource(f"https://files.invalid/{book}/{volume}")

    monkeypatch.setattr(ConfigStore, "download_number", observe_number)
    monkeypatch.setattr(CredentialPool, "preview_for_plan", observe_preview)
    monkeypatch.setattr(_connection, "ClientSession", session)
    monkeypatch.setattr(_connection.KmoeClient, "probe_mirror", probe)
    monkeypatch.setattr(_connection.KmoeClient, "refer_source", source)

    async def exercise():
        reached, release = asyncio.Event(), asyncio.Event()
        active = peak = 0

        async def transfer(request, target, *, retry_times, **kwargs):
            nonlocal active, peak
            transfers.append((sessions[request._session], retry_times))
            async with request._slots:
                active += 1
                peak = max(peak, active)
                if active == expected:
                    reached.set()
                await release.wait()
                active -= 1
            return ()

        monkeypatch.setattr(files, "download_file", transfer)
        async with api.KmdrEngine(num_workers=override) as engine:
            context = engine._context
            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            downloader = engine.get(api.FailoverReferViaDownloader)
            with pytest.raises(api.BusinessError) as invalid:
                await downloader.plan(auth.account, DETAILS, api.VolumeSelection(), api.DownloadOptions(retry=-1))
            assert invalid.value.diagnostic == "retry" and not context.plans and context._downloads is None
            request = api.DownloadOptions(connection=api.ConnectionOptions(explicit))
            plans = await asyncio.gather(*(downloader.plan(auth.account, DETAILS, api.VolumeSelection(), request) for _ in range(4)))
            assert numbers.count("num_workers") == (1 if override is None else 0)
            assert previews == [(expected, explicit or saved)] * 4
            assert not sessions and context._downloads is None and isolated_target.read_bytes() == before
            assert all(plan.view.check.available_mb == 30 for plan in plans)
            config = engine.get(api.DefaultConfigurer)
            old_view = await config.read()
            changes = (("num_workers", 2), ("retry", 4), ("proxy", "http://fixture:fixture-secret-next@proxy.invalid:8118"))
            assert (await config.set_options(api.SetOptionsRequest(changes))).changed
            receipt = await downloader.submit(plans[0])
            try:
                await asyncio.wait_for(reached.wait(), timeout=3)
                assert len(context.downloads()._workers) == expected
            finally:
                release.set()
            result = await downloader.wait(receipt.batch_id)
            assert result.summary.completed == 4 and peak == expected
            assert probes == sources == [explicit or saved] * 4 and len(sessions) == 1
            assert transfers == [(explicit or saved, 0)] * 4
            public = [asdict(value) for value in (old_view, await config.read(), *plans, receipt, result)]
            assert "fixture-secret" not in repr(public)
        assert not context.plans and context._downloads is None and all(session.closed for session in sessions)
        async with api.KmdrEngine() as restarted:
            auth = await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            await restarted.get(api.FailoverReferViaDownloader).plan(auth.account, DETAILS, api.VolumeSelection(), api.DownloadOptions())
            assert previews[-1] == (2, changes[-1][1])

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
    assert "fixture-secret" not in caplog.text
