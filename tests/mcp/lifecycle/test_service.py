"""同一真实服务上验证两代协议、启动错误与独占释放。"""

import asyncio
import json
import os
import socket
import threading
from pathlib import Path

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from kmdr.engine import ConfigInUseError, KmdrEngine
from kmdr.frontend.mcp.http import server
from kmdr.frontend.mcp.tools.queries import catalog
from tests.mcp.support import call_packet, running

AUTH = {"Authorization": "Bearer " + "A" * 43}


async def _partial_call(args, protocol):
    packet = call_packet(args, protocol, "get_quota", {})
    reader, writer = await asyncio.open_connection(args.host, args.port)
    writer.write(packet[:-1])
    await writer.drain()
    return reader, writer


def test_shutdown_wakes_partial_body(service_args, monkeypatch):
    args, _ = service_args
    received = asyncio.Event()
    dispatch = server.safety.dispatch

    async def observe(app, scope, receive, send):
        async def read():
            frame = await receive()
            if frame.get("more_body"):
                received.set()
            return frame

        await dispatch(app, scope, read, send)

    async def unexpected(*args):
        pytest.fail("停服后不能再派发新工具")

    async def exercise():
        async with running(*service_args):
            reader, writer = await _partial_call(args, "2025-11-25")
            await asyncio.wait_for(received.wait(), 3)
        try:
            assert (await reader.read()).startswith(b"HTTP/1.1 503")
        finally:
            writer.close()
            await writer.wait_closed()

    monkeypatch.setattr(server.safety, "dispatch", observe)
    monkeypatch.setattr(catalog, "get_quota", unexpected)
    asyncio.run(asyncio.wait_for(exercise(), 5))


@pytest.mark.parametrize("protocol", ["2025-11-25", "2026-07-28"])
def test_disconnect_cancels_pending_tool(service_args, monkeypatch, protocol):
    args, _ = service_args
    entered, cancelled = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()

    async def blocked(ctx, args):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise AssertionError("断连后仍在运行")

    async def exercise():
        async with running(*service_args):
            _, writer = await _partial_call(args, protocol)
            try:
                writer.write(b"}")
                await writer.drain()
                await asyncio.wait_for(entered.wait(), 2)
                writer.close()
                await writer.wait_closed()
                await asyncio.wait_for(cancelled.wait(), 2)
            finally:
                writer.close()
                release.set()

    monkeypatch.setattr(catalog, "get_quota", blocked)
    asyncio.run(asyncio.wait_for(exercise(), 8))


def test_single_engine_two_protocols(service_args, monkeypatch, capsys):
    events = []

    class Observed(KmdrEngine):
        async def __aenter__(self):
            events.append("enter")
            return await super().__aenter__()

        async def __aexit__(self, *args):
            await super().__aexit__(*args)
            events.append("exit")

    monkeypatch.setattr(server, "KmdrEngine", Observed)

    async def exercise():
        async with running(*service_args) as url, httpx2.AsyncClient(headers=AUTH, trust_env=False) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                await client.list_tools()
                assert client.protocol_version >= "2026-07-28"
            legacy = await http.post(
                url,
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "offline", "version": "1"}},
                },
            )
            assert legacy.status_code == 200 and legacy.json()["result"]["protocolVersion"] == "2025-11-25"
            with pytest.raises(ConfigInUseError):
                async with KmdrEngine():
                    pytest.fail("服务应始终持有独占")
            assert events == ["enter"]
        assert events == ["enter", "exit"]
        async with KmdrEngine():
            pass

    asyncio.run(exercise())
    err = capsys.readouterr().err
    assert f"127.0.0.1:{service_args[0].port}/mcp" in err and service_args[0].dest in err and "启动参数" in err
    assert "A" * 43 not in err


@pytest.mark.parametrize("kind", ["busy", "missing_dir", "invalid_token", "invalid_workers", "save_failed", "port"])
def test_startup_failure_releases_exclusive_and_socket(service_args, kind, monkeypatch, capsys):
    args, listener = service_args
    target = Path.home() / ".kmdr"
    if kind == "missing_dir":
        args.dest = str(target.parent / "missing")
    if kind == "invalid_token":
        target.write_bytes(b'{"mcp":{"access_token":"private-marker"}}')
    if kind == "invalid_workers":
        target.write_bytes(b'{"option":{"num_workers":0}}')
    if kind == "save_failed":
        target.write_bytes(b"{}")

        def fail(*args):
            raise PermissionError("private-marker")

        monkeypatch.setattr(os, "replace", fail)
    original = target.read_bytes()
    if kind == "port":
        listener.listen()
    else:
        listener.close()

    async def exercise():
        if kind == "busy":
            async with KmdrEngine():
                assert await asyncio.to_thread(server.serve, args) == 14
        else:
            assert await asyncio.to_thread(server.serve, args) == (41 if kind in ("missing_dir", "invalid_workers") else 11)
        async with KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), 10))
    listener.close()
    with socket.socket() as probe:
        probe.bind((args.host, args.port))
    assert target.read_bytes() == original
    out, err = capsys.readouterr()
    assert not out and "private-marker" not in err and "Traceback" not in err and "A" * 43 not in err


def test_listener_failure_after_lifespan_releases_config(service_args, monkeypatch):
    args, listener = service_args

    async def fail(*args, **kwargs):
        raise OSError("监听器启动失败")

    async def exercise():
        app = server.ServiceApp(args)
        monkeypatch.setattr(asyncio.get_running_loop(), "create_server", fail)
        with pytest.raises(OSError):
            await server.make_server(app).serve(sockets=[listener])
        assert app._ready is None
        async with KmdrEngine():
            pass

    asyncio.run(asyncio.wait_for(exercise(), 10))


def test_cancel_during_first_write_never_serves(service_args, monkeypatch, capsys):
    args, listener = service_args
    target = Path.home() / ".kmdr"
    target.write_bytes(b"{}")
    writing, release = threading.Event(), threading.Event()
    replace = os.replace

    def blocked(*paths):
        writing.set()
        assert release.wait(5)
        replace(*paths)

    async def exercise():
        app = server.ServiceApp(args)
        http = server.make_server(app)
        task = asyncio.create_task(http.serve(sockets=[listener]))
        try:
            assert await asyncio.to_thread(writing.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and target.read_bytes() == b"{}"
            with pytest.raises(ConfigInUseError):
                async with KmdrEngine():
                    pytest.fail("替换结束前不得释放独占")
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not http.started and app._ready is None
        async with KmdrEngine():
            assert len(json.loads(target.read_bytes())["mcp"]["access_token"]) == 43

    monkeypatch.setattr(os, "replace", blocked)
    asyncio.run(asyncio.wait_for(exercise(), 10))
    output = capsys.readouterr()
    assert not output.out and "MCP 监听" not in output.err


def test_cancel_service_joins_engine_close(service_args, monkeypatch):
    args, listener = service_args
    closing = asyncio.Event()
    release = asyncio.Event()

    class Observed(KmdrEngine):
        async def __aexit__(self, *args):
            closing.set()
            await release.wait()
            await super().__aexit__(*args)

    async def exercise():
        app = server.ServiceApp(args)
        http = server.make_server(app)
        task = asyncio.create_task(http.serve(sockets=[listener]))
        try:
            while not http.started:
                if task.done():
                    pytest.fail("启动失败")
                await asyncio.sleep(0.01)
            task.cancel()
            await closing.wait()
            task.cancel()
            with pytest.raises(ConfigInUseError):
                async with KmdrEngine():
                    pytest.fail("清理完成前不可复用配置")
            assert not task.done()
        finally:
            release.set()
            http.should_exit = True
        with pytest.raises(asyncio.CancelledError):
            await task
        async with KmdrEngine():
            pass
        assert json.loads((Path.home() / ".kmdr").read_bytes())["mcp"]["access_token"] == "A" * 43

    monkeypatch.setattr(server, "KmdrEngine", Observed)
    asyncio.run(asyncio.wait_for(exercise(), 10))
