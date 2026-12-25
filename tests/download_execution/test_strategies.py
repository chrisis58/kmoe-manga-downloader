"""四种固定映射使用同一批次契约；只有池模式在执行时预留和结算。"""

import asyncio
import inspect
import json
from pathlib import Path

import pytest
from aiohttp import web

from kmdr import engine as api
from kmdr.engine import FailoverDownloader
from kmdr.engine._accounts.pool import Reservation
from kmdr.engine._downloads.single import construct_callback

from .site import BODY, BOOK, Call, file_for, plan, running, volume

STRATEGIES = (
    (api.ReferViaDownloader, "refer", False),
    (api.DirectDownloader, "direct", False),
    (api.FailoverReferViaDownloader, "refer", True),
    (api.FailoverDirectDownloader, "direct", True),
)


def test_callback_template(shell):
    assert all(construct_callback(value) is None for value in (None, "", "  ", 42))
    callback = construct_callback("  echo '{b.id}:{b.name}:{v.index}:{v.name}'  ")
    assert callback(BOOK, volume()) == 0
    shell.assert_called_once_with("echo '123:书:样本/A:1:卷?1'", shell=True, check=True)


def test_new_strategy_name_preserves_source_policy_without_registering_it(account_file):
    """只增加两个组件，不更新引擎导出表、前端注册表或调度器。"""

    @api.component
    class CustomSource(api.DirectDownloader):
        strategy = "custom"

    @api.component
    class CustomPool(api.FailoverDownloader):
        delegate = CustomSource

    path = account_file()

    async def run():
        async with running() as (engine, account, site):
            downloader = engine.get(CustomPool)
            preview = await plan(downloader, account, disable_multi_part=True)
            assert (preview.view.strategy, preview.view.use_pool) == ("custom", True)
            assert not site.calls and id(CustomSource) not in engine._context._components
            target = file_for(preview)
            target.parent.mkdir()
            Path(str(target) + ".downloading").write_bytes(b"abc")
            # 通过另一种实现提交，仍须按计划绑定的委托发送身份、续传并确认一次。
            receipt = await engine.get(api.ReferViaDownloader).submit(preview)
            assert receipt.snapshot.tasks[0].filename == target.name
            assert (await downloader.wait(receipt.batch_id)).summary == api.BatchSummary(1, completed=1)
            assert site.calls == [Call("direct", "alpha", "01", "bytes=3-")]
            assert target.read_bytes() == BODY
        assert json.loads(path.read_bytes())["cred_pool"][0]["user_quota"]["unsynced_usage"] == 2

    asyncio.run(run())


@pytest.mark.parametrize("kind,method,pooled", STRATEGIES)
@pytest.mark.parametrize("vip", [False, True])
def test_strategy_resume_skip_delegate_and_callback(account_file, shell, kind, method, pooled, vip):
    path = account_file(vip=vip)
    samples = Path(__file__).parents[1] / "baseline" / "fixtures" / "download"
    prefix = (samples / "single-prefix.bin").read_bytes()

    async def run():
        async with running() as (engine, account, site):
            assert inspect.isabstract(FailoverDownloader)
            with pytest.raises(api.BusinessError):
                engine.get(FailoverDownloader)
            downloader = engine.get(kind)
            base = api.ReferViaDownloader if method == "refer" else api.DirectDownloader
            p = await plan(downloader, account, callback="  echo {v.name}  ", disable_multi_part=True, try_multi_part=True)
            assert (p.view.strategy, p.view.use_pool) == (method, pooled)
            assert not site.calls
            if pooled:
                assert id(base) not in engine._context._components
            target = file_for(p)
            target.parent.mkdir()
            temporary = Path(str(target) + ".downloading")
            temporary.write_bytes(prefix)
            receipt = await downloader.submit(p)
            result = await downloader.wait(receipt.batch_id)
            assert result.summary == api.BatchSummary(1, completed=1)
            assert engine._context._components[id(base)] is engine.get(base)
            resumed = vip or method == "direct"
            span = f"bytes={len(prefix)}-" if resumed else None
            if method == "refer":
                assert site.calls == [Call("refer", "alpha", "01", None), Call("file", None, "01", span)]
            else:
                assert site.calls == [Call("direct", "alpha", "01", span)]
            assert target.read_bytes() == (prefix + BODY[len(prefix) :] if resumed else BODY) and not temporary.exists()
            site.calls.clear()
            again = await downloader.submit(p)
            assert (await downloader.wait(again.batch_id)).summary == api.BatchSummary(1, skipped=1)
            assert not site.calls
            shell.assert_called_once_with("echo 卷?1", shell=True, check=True)
        member = json.loads(path.read_bytes())["cred_pool"][0]
        quota = member["vip_quota" if vip else "user_quota"]
        assert quota.get("unsynced_usage", 0) == (2 if pooled else 0)

    asyncio.run(run())


@pytest.mark.parametrize("kind,method,pooled", STRATEGIES)
def test_stream_retry_and_cancel_preserve_checkpoint(account_file, monkeypatch, shell, kind, method, pooled):
    path = account_file()
    original = asyncio.sleep

    async def no_backoff(delay, *args, **kwargs):
        await original(0 if delay == 3 else delay, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", no_backoff)

    async def run():
        retry, release = asyncio.Event(), asyncio.Event()
        attempts = 0

        async def serve(request, call):
            nonlocal attempts
            if call.kind == "refer":
                return None
            attempts += 1
            if attempts == 1:
                return web.Response(status=503)
            response = web.StreamResponse(headers={"Content-Length": "8"})
            await response.prepare(request)
            await response.write(BODY[:2])
            retry.set()
            await release.wait()
            return response

        async with running(serve) as (engine, account, site):
            d = engine.get(kind)
            p = await plan(d, account, retry=1, disable_multi_part=True, callback="echo {v.name}")
            batch = (await d.submit(p)).batch_id

            async def written():
                async for snapshot in d.watch(batch, min_interval=0):
                    if snapshot.tasks[0].completed_bytes == 2:
                        return
                pytest.fail("没有取得下载进度")

            try:
                await asyncio.wait_for(retry.wait(), 5)
                await asyncio.wait_for(written(), 5)
                task = d.get_batch(batch).tasks[0]
                assert (task.retry_count, task.retries_left, task.completed_parts, task.fell_back) == (1, 1, (), False)
                await d.cancel_batch(batch)
                result = await d.wait(batch)
            finally:
                release.set()
            assert result.summary == api.BatchSummary(1, cancelled=1)
            assert attempts == 2 and sum(c.kind == "refer" for c in site.calls) == int(method == "refer")
            assert not file_for(p).exists() and Path(str(file_for(p)) + ".downloading").read_bytes() == BODY[:2]
            shell.assert_not_called()
        assert json.loads(path.read_bytes())["cred_pool"][0]["user_quota"].get("unsynced_usage", 0) == (2 if pooled else 0)

    asyncio.run(run())


@pytest.mark.parametrize("method", ["refer", "direct"])
@pytest.mark.parametrize("mode", ["ordinary", "expired", "exhausted"])
def test_failover_conditions_and_next_volume(account_file, method, mode):
    path = account_file(2)

    async def serve(request, call):
        if call.account == "alpha" or mode == "exhausted":
            if mode == "ordinary":
                return web.Response(status=403)
            return web.Response(status=302, headers={"Location": "/login.php"})

    async def run():
        async with running(serve, workers=1) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader if method == "direct" else api.FailoverReferViaDownloader)
            volumes = (volume(1), volume(2)) if mode == "expired" else (volume(),)
            p = await plan(d, account, *volumes, disable_multi_part=True)
            result = await d.wait((await d.submit(p)).batch_id)
            if mode == "expired":
                assert result.summary == api.BatchSummary(2, completed=2)
                assert result.volumes[1].warnings == ()
                expected = [("alpha", "01"), ("beta", "01"), ("beta", "02")]
            else:
                assert result.summary == api.BatchSummary(1, failed=1)
                assert result.first_failure.code == (23 if mode == "exhausted" else 51)
                expected = [("alpha", "01"), ("beta", "01")] if mode == "exhausted" else [("alpha", "01")]
            assert result.warnings == result.volumes[0].warnings == (() if mode == "ordinary" else (api.Notice.ACCOUNT_EXPIRED,))
            assert [(c.account, c.volume) for c in site.calls if c.kind == method] == expected
            assert not (await engine._context.pool())._reservations
        saved = json.loads(path.read_bytes())
        assert saved["username"] == "alpha"
        assert saved["cred_pool"][0].get("status", "active") == ("active" if mode == "ordinary" else "invalid")
        if mode != "ordinary":
            async with api.KmdrEngine() as restarted:
                with pytest.raises(api.BusinessError) as caught:
                    await restarted.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
                assert caught.value.code == 21

    asyncio.run(run())


@pytest.mark.parametrize("age", [0, 60])
@pytest.mark.parametrize("count", [1, 2])
def test_overestimated_balance_rejection_does_not_replay(account_file, age, count):
    path = account_file(count, age=age)

    async def serve(request, call):
        if call.kind == "refer" and call.account == "alpha":
            return web.json_response({"code": 403, "msg": "達到下載額度限制"})

    async def run():
        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverReferViaDownloader)
            p = await plan(d, account)
            result = await d.wait((await d.submit(p)).batch_id)
            assert result.warnings == result.volumes[0].warnings == (api.Notice.QUOTA_REJECTED,)
            expected = [Call("refer", "alpha", "01", None)]
            if age:
                expected.append(Call("account", "alpha", None, None))
            if count == 2:
                expected.extend([Call("refer", "beta", "01", None), Call("file", None, "01", None)])
                assert result.summary.completed == 1
            else:
                assert result.first_failure.code == 23
            assert site.calls == expected
        user = json.loads(path.read_bytes())["cred_pool"][0]["user_quota"]
        assert (user["total"], user["unsynced_usage"]) == ((100, 0) if age else (200, 2))

    asyncio.run(run())


@pytest.mark.parametrize("case,code,charged", [("http", 51, 0), ("rejected", 51, 2), ("parse", 53, 2), ("cancel", None, 2), ("fallback", None, 2)])
def test_confirm_point(account_file, monkeypatch, shell, case, code, charged):
    path = account_file()

    async def run():
        confirmed, release = asyncio.Event(), asyncio.Event()
        commits = []
        commit = Reservation.commit

        def observe(tx):
            commits.append(tx)
            commit(tx)
            confirmed.set()

        monkeypatch.setattr(Reservation, "commit", observe)

        async def serve(request, call):
            if case == "http":
                return web.Response(status=503)
            if case == "rejected":
                return web.json_response({"code": 403, "msg": "private-link"})
            if case == "parse":
                return web.Response(text="{private-link")
            if case == "cancel":
                response = web.StreamResponse()
                await response.prepare(request)
                await response.write(b"{")
                await release.wait()
                return response
            if call.span:
                return web.Response(body=BODY)

        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverDirectDownloader if case == "fallback" else api.FailoverReferViaDownloader)
            p = await plan(d, account, callback="echo {v.name}")
            batch = (await d.submit(p)).batch_id
            try:
                if case == "cancel":
                    await asyncio.wait_for(confirmed.wait(), 5)
                    await d.cancel_batch(batch)
                result = await d.wait(batch)
            finally:
                release.set()
            assert len(commits) == int(bool(charged))
            assert not (await engine._context.pool())._reservations
            assert "private-link" not in repr(result)
            task = d.get_batch(batch).tasks[0]
            assert task.fell_back is (case == "fallback")
            assert (task.completed_parts, task.retry_count, task.retries_left) == ((), 0, None)
            if case == "fallback":
                assert result.summary.completed == 1 and file_for(p).read_bytes() == BODY
                assert site.calls == [Call("direct", "alpha", "01", "bytes=0-0"), Call("direct", "alpha", "01", None)]
                shell.assert_called_once()
            else:
                assert site.calls == [Call("refer", "alpha", "01", None)]
                if case == "cancel":
                    assert result.summary.cancelled == 1
                else:
                    assert result.first_failure.code == code
                shell.assert_not_called()
        assert json.loads(path.read_bytes())["cred_pool"][0]["user_quota"].get("unsynced_usage", 0) == charged

    asyncio.run(run())
