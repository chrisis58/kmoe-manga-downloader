"""只供 tests.offline_mcp_pair 固定隔离引导使用。服务和 CLI 分属两个持续存活的进程。"""

import asyncio
import io
import json
import os
import socket
import sys
from contextlib import ExitStack, asynccontextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


def _command(*args):
    from kmdr.main import entry_point

    output = io.StringIO()
    with patch.object(sys, "argv", ["kmdr", *args]), redirect_stdout(output), redirect_stderr(output):
        try:
            entry_point()
        except SystemExit as exc:
            code = exc.code
        else:
            code = 0
    assert output.getvalue() and "A" * 43 not in output.getvalue()
    return code


async def _contend(target, expect, report):
    accesses = []

    def audit(event, args):
        if event in ("open", "os.remove", "os.rename"):
            for path in args[: 2 if event == "os.rename" else 1]:
                if isinstance(path, (str, bytes, os.PathLike)) and Path(os.fsdecode(path)).resolve() == target:
                    accesses.append(event)

    sys.addaudithook(audit)
    for _ in range(2):
        await expect("busy")
        assert await asyncio.to_thread(_command, "config", "--set", "retry=7") == 14
        assert await asyncio.to_thread(_command, "--help") == 0
        assert await asyncio.to_thread(_command, "mcp", "serve", "--help") == 0
        assert not accesses
        report("busy")
    await expect("reopen")
    assert await asyncio.to_thread(_command, "config", "--set", "retry=7") == 0
    assert "open" in accesses and "os.rename" in accesses
    report("reopened")


@asynccontextmanager
async def _running():
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from kmdr.frontend.mcp.http.server import ServiceApp, make_server
    from kmdr.frontend.mcp.local.cli import argument_parser

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = ServiceApp(argument_parser().parse_args(["serve", "--port", str(port)]))
        server = make_server(app)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise AssertionError("服务启动失败")
                await asyncio.sleep(0.01)
            url = f"http://127.0.0.1:{port}/mcp"
            async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + "A" * 43}, trust_env=False) as http:
                async with Client(streamable_http_client(url, http_client=http)) as client:
                    yield client
        finally:
            server.should_exit = True
            await task
            assert not app.failure


async def _service(target, expect, report):
    from kmdr import engine as api
    from kmdr.kmoe._account import AccountProfile, RemoteAllowance
    from kmdr.kmoe._pages import BookDetails
    from kmdr.kmoe.client import KmoeClient
    from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

    await expect("serve")
    config = {"username": "alpha", "cookie": {"sid": "alpha"}, "mcp": {"access_token": "A" * 43}, "option": {"num_workers": 1, "format": "epub"}}
    target.touch(mode=0o600, exist_ok=False)
    target.write_text(json.dumps(config), encoding="ascii")
    book = BookInfo("A", "Book", "/c/A.htm", "Author", "", "")
    volumes = tuple(VolInfo(str(i), "fixture", False, VolumeType.VOLUME, i, f"Vol{i}", 1, 1.0) for i in (1, 2))
    published = Path.cwd() / book.name / "[Kmoe][Book][Vol1].epub"
    entered = asyncio.Event()

    async def download(self, task, context):
        if task.volume.id == "1":
            assert Path(task.target_path) == published
            published.parent.mkdir(exist_ok=True)
            published.write_bytes(b"fictional-volume")
            return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            # 只有真实关闭路径已经取消在途工作、且仍等待其收尾时，才允许 B 再次竞争。
            report("closing")
            await expect("release")
            raise

    profile = AccountProfile("fixture", 1, False, RemoteAllowance(1, 200, 0), None, {"sid": "alpha"})
    with (
        patch.object(KmoeClient, "probe_mirror", return_value="https://kxx.moe"),
        patch.object(KmoeClient, "account", return_value=profile),
        patch.object(KmoeClient, "book_details", return_value=BookDetails(book, volumes)),
        patch.object(api.ReferViaDownloader, "_download_volume", download),
    ):
        async with _running() as client:
            result = await client.call_tool("submit_download", {"book_url": book.url, "filters": {"type": "all"}})
            assert not result.is_error
            receipt = result.structured_content["data"]
            await entered.wait()
            batch_id, task_id = receipt["batch_id"], receipt["tasks"][1]["task_id"]
            progress = await client.call_tool("get_progress", {"batch_id": batch_id})
            assert progress.structured_content["data"]["summary"]["completed"] == 1
            assert published.read_bytes() == b"fictional-volume"
            report("started")
            await expect("close")
        report("released")
        await expect("restart")
        assert json.loads(target.read_bytes())["option"]["retry"] == 7
        async with _running() as client:
            for key, value in (("batch_id", batch_id), ("task_id", task_id)):
                previous = await client.call_tool("get_progress", {key: value})
                assert previous.is_error and previous.structured_content["error"]["code"] == 49
            preview = await client.call_tool("plan_download", {"book_url": book.url, "volume_ids": ["1"]})
            assert preview.structured_content["data"]["summary"] == {"selected": 1, "pending": 0, "skipped": 1}
            assert published.read_bytes() == b"fictional-volume"
        report("verified")


async def run_role(role, shared_target, private_target, receive, report, *, crash=False):
    from kmdr.engine._runtime import exclusive

    async def expect(action):
        if await receive() != action:
            raise RuntimeError("MCP 双角色协议次序错误")

    target = shared_target.resolve()
    assert not crash and role in ("a", "b") and target != private_target.resolve()
    assert target == Path(os.environ["KMDR_OFFLINE_ROOT"]).parent / "shared" / ".kmdr"
    with ExitStack() as stack:
        stack.enter_context(patch.object(exclusive, "_config_path", return_value=target))
        if os.name == "nt":
            # 与 private_config 夹具相同，虚构配置的临时目录可能同时授权给运行器。
            # 本节点只验证真实跨进程独占，不把它作为原生 DACL 通过的证据。
            from kmdr.engine._config import privacy

            stack.enter_context(patch.object(privacy, "_check_windows_acl", lambda handle, *, directory: False))
        await (_service if role == "a" else _contend)(target, expect, report)
    await expect("stop")
    report("stopped")
