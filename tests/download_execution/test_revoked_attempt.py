"""等待期间失效的授权不得发出后续带身份的请求，已确认的用量照常保留。"""

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kmdr import engine as api
from kmdr.engine._accounts.pool import Reservation
from kmdr.engine._config import store as _config
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.engine._transfer import files as _transfer

from .site import BODY, Call, file_for, plan, running, volume


@pytest.mark.parametrize("kind", [api.FailoverReferViaDownloader, api.FailoverDirectDownloader])
def test_file_host_different_port_receives_no_application_identity(kind, account_file):
    account_file()

    async def run():
        received = []

        async def file(request):
            received.append((request.headers.get("Cookie"), request.headers.get("Authorization"), request.headers.get("Range")))
            response = web.Response(body=BODY)
            response.set_cookie("sid", "untrusted")
            return response

        async def source(request, call):
            link = str(cdn.make_url("/file?token=private-link"))
            if call.kind == "refer":
                return web.json_response({"code": 200, "url": link})
            return web.Response(status=302, headers={"Location": link})

        app = web.Application()
        app.router.add_get("/file", file)
        async with TestServer(app, host="127.0.0.1") as cdn, running(source) as (engine, account, site):
            d = engine.get(kind)
            p = await plan(d, account, try_multi_part=True)
            result = await d.wait((await d.submit(p)).batch_id)
            assert result.summary.completed == 1 and file_for(p).read_bytes() == BODY
            assert all(c.account == "alpha" for c in site.calls)
            assert received == [(None, None, "bytes=0-0"), (None, None, None)]
            assert (await engine._context.pool()).available(account) == 198
            assert "private-link" not in repr(result)

    asyncio.run(run())


@pytest.mark.parametrize("method", ["direct", "refer"])
@pytest.mark.parametrize("change", ["mirror", "credential"])
def test_queued_request_revalidates_before_sending(account_file, monkeypatch, method, change):
    account_file()

    async def run():
        waiting = asyncio.Event()

        class Gate(asyncio.Semaphore):
            async def acquire(self):
                waiting.set()
                return await super().acquire()

        gate = Gate(0)
        if method == "refer":
            original = KmoeGateway.refer_source_for

            async def queue(gateway, *args, **kwargs):
                gateway._request_slots = gate
                return await original(gateway, *args, **kwargs)

            monkeypatch.setattr(KmoeGateway, "refer_source_for", queue)
        else:
            original = _transfer.FileRequest.__init__

            def queue(request, session, slots, *args, **kwargs):
                original(request, session, gate, *args, **kwargs)

            monkeypatch.setattr(_transfer.FileRequest, "__init__", queue)

        async with running() as (engine, account, site):
            accounts = await engine._context.accounts()
            sent = accounts.capture(account)
            d = engine.get(api.FailoverDirectDownloader if method == "direct" else api.FailoverReferViaDownloader)
            p = await plan(d, account)
            batch = (await d.submit(p)).batch_id
            try:
                await asyncio.wait_for(waiting.wait(), 5)
                if change == "mirror":
                    await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest("https://next.invalid"))
                else:
                    await accounts.invalidate(sent)
            finally:
                gate.release()
            result = await asyncio.wait_for(d.wait(batch), 5)
            assert not site.calls and not file_for(p).exists()
            assert result.first_failure.code == (51 if change == "mirror" else 23)
            assert not (await engine._context.pool())._reservations

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["fallback", "part"])
def test_direct_rechecks_revocation_after_probe_and_while_queued(stage, account_file, monkeypatch):
    path = account_file(2)
    monkeypatch.setattr(_transfer, "determine_chunk_size", lambda file_size: 4)

    async def run():
        blocked, release = asyncio.Event(), asyncio.Event()

        async def serve(request, call):
            if call.account == "alpha" and ((stage == "fallback" and call.span == "bytes=0-0") or (stage == "part" and call.span != "bytes=0-0")):
                blocked.set()
                await release.wait()
                if stage == "fallback":
                    return web.Response(body=BODY)

        async with running(serve, workers=1) as (engine, account, site):
            accounts = await engine._context.accounts()
            sent = accounts.capture(account)
            d = engine.get(api.FailoverDirectDownloader)
            p = await plan(d, account)
            submission = await d.submit(p)
            try:
                await asyncio.wait_for(blocked.wait(), 5)
                await accounts.invalidate(sent)
            finally:
                release.set()
            result = await asyncio.wait_for(d.wait(submission.batch_id), 5)
            assert result.summary.completed == 1 and file_for(p).read_bytes() == BODY
            alpha = [c for c in site.calls if c.account == "alpha"]
            assert len(alpha) == (1 if stage == "fallback" else 2)
            assert site.calls[len(alpha)] == Call("direct", "beta", "01", "bytes=0-0")
        members = json.loads(path.read_bytes())["cred_pool"]
        assert members[0]["status"] == "invalid"
        assert [m["user_quota"]["unsynced_usage"] for m in members] == [2, 2]

    asyncio.run(run())


@pytest.mark.parametrize("expired", [False, True])
def test_detached_member_keeps_inflight_attempt_only_until_confirmed_expiry(expired, account_file):
    path = account_file(2)

    async def run():
        starts = {key: asyncio.Event() for key in ("01", "02")}
        releases = {key: asyncio.Event() for key in starts}

        async def serve(request, call):
            if call.account == "beta" and call.span == "bytes=0-0":
                starts[call.volume].set()
                await releases[call.volume].wait()
                if call.volume == "02" and expired:
                    return web.Response(status=302, headers={"Location": "/login.php"})
                return web.Response(body=BODY)

        async with running(serve) as (engine, _, site):
            beta = (await engine._context.accounts()).members()[1]
            d = engine.get(api.FailoverDirectDownloader)
            first = await d.submit(await plan(d, beta, volume(1)))
            second = await d.submit(await plan(d, beta, volume(2)))
            try:
                await asyncio.wait_for(asyncio.gather(*(event.wait() for event in starts.values())), 5)
                manager = engine.get(api.DefaultAccountManager)
                assert (await manager.remove(api.AccountRequest("beta"))).changed
                releases["02"].set()
                assert (await asyncio.wait_for(d.wait(second.batch_id), 5)).summary.completed == 1
            finally:
                for event in releases.values():
                    event.set()
            assert (await asyncio.wait_for(d.wait(first.batch_id), 5)).summary.completed == 1
            for key in starts:
                calls = [call for call in site.calls if call.volume == key]
                assert calls[0] == Call("direct", "beta", key, "bytes=0-0")
                assert calls[1].account == ("alpha" if expired else "beta")
                if expired:
                    assert all(call.account == "alpha" for call in calls[1:])
        members = json.loads(path.read_bytes())["cred_pool"]
        assert [m["username"] for m in members] == ["alpha"]
        assert members[0]["user_quota"].get("unsynced_usage", 0) == (4 if expired else 0)

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["parse", "cancel", "success"])
def test_save_warning_survives_cancellation_or_failure(mode, account_file, monkeypatch):
    account_file()

    async def run():
        confirmed, release = asyncio.Event(), asyncio.Event()
        commit = Reservation.commit

        def observe(tx):
            commit(tx)
            confirmed.set()

        def fail(*args):
            raise OSError("private-config")

        async def serve(request, call):
            if mode == "parse":
                return web.Response(text="{")
            if mode == "cancel":
                response = web.StreamResponse()
                await response.prepare(request)
                await release.wait()
                return response

        async with running(serve) as (engine, account, site):
            d = engine.get(api.FailoverReferViaDownloader)
            p = await plan(d, account)
            monkeypatch.setattr(Reservation, "commit", observe)
            with monkeypatch.context() as patch:
                patch.setattr(_config, "_write", fail)
                batch = (await d.submit(p)).batch_id
                try:
                    await asyncio.wait_for(confirmed.wait(), 5)
                    if mode == "cancel":
                        await d.cancel_batch(batch)
                    result = await asyncio.wait_for(d.wait(batch), 5)
                finally:
                    release.set()
            assert result.warnings == result.volumes[0].warnings == (api.Notice.SAVE_FAILED,)
            assert "private-config" not in repr(result)
            if mode == "parse":
                assert result.first_failure.code == 53
            elif mode == "cancel":
                assert result.summary.cancelled == 1
            else:
                assert result.summary.completed == 1

    asyncio.run(run())
