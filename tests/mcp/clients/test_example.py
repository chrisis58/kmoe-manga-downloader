"""在模拟站点和真实回环服务上执行示例，直接检查调用及结构化对象，不解析终端输出。"""

import asyncio
import sys
from dataclasses import replace
from unittest.mock import Mock

import pytest

from examples import mcp_client
from kmdr import engine as api
from kmdr.frontend.mcp.http import server
from tests.mcp.support import running


@pytest.fixture
def example(service_args, monkeypatch, capsys):
    port = service_args[0].port
    show = Mock(wraps=mcp_client.show)
    monkeypatch.setattr(mcp_client, "show", show)

    async def invoke(*responses, batch=None, cancel=False, expected=0):
        show.reset_mock()
        answer = Mock(side_effect=responses)
        monkeypatch.setattr("builtins.input", answer)
        assert await mcp_client.run("A" * 43, port=port, batch=batch, cancel=cancel) == expected
        assert answer.call_count == len(responses)
        output = capsys.readouterr()
        for secret in ("A" * 43, "alpha", "beta", "fixture-private"):
            assert secret not in output.out + output.err
        return [item.args[1] for item in show.call_args_list]

    return invoke


def test_browse_by_name_and_confirm_exact_id(service_args, download_site, example, monkeypatch):
    site = download_site
    site.volumes += tuple(replace(site.volumes[-1], id=f"x{i}", name="特別篇", index=i) for i in range(20))
    site.volumes += (replace(site.volumes[-1], id="007", name="特別篇", index=99),)
    site.book = replace(site.book, description="确认提交")
    site.balances["alpha"] = 0
    executed = []
    started = asyncio.Event()

    async def transfer(self, task, context):
        executed.append(task.volume.id)
        started.set()
        return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

    monkeypatch.setattr(api.ReferViaDownloader, "_download_volume", transfer)

    async def exercise():
        async with running(*service_args):
            details, first, second, warnings, plan = await example(site.book.url, "特別", "", "007", "")
            assert details["volume_summary"]["total"] == 24
            assert first["total"] == 21 and len(first["volumes"]) == 20
            assert second["page"] == 2 and second["volumes"][0]["id"] == "007"
            assert plan["selected"] == second["volumes"] and plan["check"]["insufficient"]
            assert [item["code"] for item in warnings] == ["INSUFFICIENT"]
            assert not executed and len(site.pages) == 4
            # 不能输入未出现在本页的卷 ID；同名卷不自动选取。
            assert len(await example(site.book.url, "特別", "007")) == 2
            assert not executed and len(site.pages) == 6
            *_, receipt = await example(site.book.url, "特別", "", "007", "确认提交")
            assert receipt["batch_id"] and receipt["tasks"][0]["volume"]["id"] == "007"
            await started.wait()
            assert len(site.pages) == 11

    asyncio.run(asyncio.wait_for(exercise(), 20))
    assert executed == ["007"]


def test_reconnect_cancel_failure_and_expiry(service_args, download_site, example, monkeypatch):
    monkeypatch.setattr(server, "KmdrEngine", lambda **kw: api.KmdrEngine(history_limit=1, **kw))

    async def exercise():
        active = asyncio.get_running_loop().create_future()

        async def transfer(self, task, context):
            if task.volume.id == "01":
                active.set_result(self)
                await asyncio.Event().wait()
            raise api.BusinessError(51, diagnostic="FILE_REQUEST_FAILED") from RuntimeError("fixture-private")

        monkeypatch.setattr(api.ReferViaDownloader, "_download_volume", transfer)
        url = download_site.book.url
        async with running(*service_args):
            *_, receipt = await example(url, "", "01", "确认提交")
            downloader = await active
            batch = receipt["batch_id"]
            (current,) = await example("", batch=batch, cancel=True)
            assert current["state"] == "running"
            before, stopping = await example("确认取消", batch=batch, cancel=True)
            assert before == current and stopping["state"] == "stopping"
            await downloader.wait(batch)
            (finished,) = await example(batch=batch)
            assert finished["state"] == "cancelled"
            *_, other = await example(url, "第二", "02", "确认提交")
            await downloader.wait(other["batch_id"])
            snapshot, cause = await example(batch=other["batch_id"])
            assert snapshot["state"] == "failed" and snapshot["result"]["first_failure"] == cause
            assert cause["code"] == 51 and cause["diagnostic"] == "FILE_REQUEST_FAILED"
            (error,) = await example(batch=batch, expected=49)
            assert error["code"] == 49 and len(download_site.pages) == 8

    asyncio.run(asyncio.wait_for(exercise(), 20))


def test_example_does_not_prompt_for_secrets_when_redirected(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["mcp_client.py"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    prompt = Mock(side_effect=AssertionError("不应读取令牌"))
    monkeypatch.setattr(mcp_client.getpass, "getpass", prompt)
    assert mcp_client.main() == 2
    prompt.assert_not_called()
