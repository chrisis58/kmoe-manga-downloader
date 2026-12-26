"""通过 SDK 两版协议验证发现、调用、错误和只读结果投影，不依赖站点或真实配置。"""

import asyncio
import json
from dataclasses import replace

import pytest

from tests.mcp.support import running

MARKER = "fictional-secret-mark"
BOOK = {"book_url": "/c/aZ90.htm"}
TOOLS = ("search_books", "get_quota", "get_book_details", "search_volumes", "plan_download", "submit_download", "get_progress", "cancel_batch")


def _server(tools):
    from kmdr.engine import AccessSummary, KmdrEngine
    from kmdr.frontend.mcp.protocol.server import ToolServer

    return ToolServer(KmdrEngine(), AccessSummary(MARKER, "explicit"), tools)


def _with_handler(handler):
    from kmdr.frontend.mcp.tools.registry import builtins

    return _server(replace(spec, handler=handler) for spec in builtins())


def _payload(result, code=None):
    assert result.is_error is (code is not None)
    assert len(result.content) == 1
    assert MARKER not in result.model_dump_json()
    payload = result.structured_content
    assert set(payload) == {"data", "warnings", "error"}
    assert json.loads(result.content[0].text) == payload
    if code is not None:
        assert payload["data"] is None
        assert payload["error"]["code"] == code
        assert {"reason", "hint", "diagnostic"} <= payload["error"].keys()
    else:
        assert payload["error"] is None
        assert isinstance(payload["data"], dict)
    return payload


@pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])
def test_discovery_and_calls(mode):
    from mcp import Client, MCPError

    from kmdr.engine import BusinessError, CapacityError, CapacityReason, Notice
    from kmdr.frontend.mcp.protocol.results import CALLBACK_DISABLED

    calls = []

    async def search(ctx, args):
        calls.append(args.keyword)
        if args.keyword == "告警":
            ctx.warn(Notice.DEGRADED, Notice.DEGRADED, CALLBACK_DISABLED, Notice.INSUFFICIENT)
        if args.keyword == "凭证":
            ctx.warn(Notice.SAVE_FAILED)
            raise BusinessError(21) from RuntimeError(MARKER)
        if args.keyword in CapacityReason.__members__:
            raise CapacityError(CapacityReason[args.keyword], required=5, available=3)
        if args.keyword == "异常":
            raise RuntimeError(MARKER)
        if args.keyword == "额外输出":
            return {"books": [], "count": 0, "page": 1, "total_pages": 0, "private": MARKER}
        return {"books": [], "count": 0, "page": args.page, "total_pages": None}

    async def exercise():
        server = _with_handler(search)
        async with Client(server, mode=mode) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tuple(tools) == TOOLS
            for tool in tools.values():
                assert tool.input_schema["additionalProperties"] is False
                assert tool.output_schema["type"] == "object"
                assert set(tool.output_schema["properties"]) == {"data", "warnings", "error"}
                assert len(tool.output_schema["oneOf"]) == 2
            assert '"volumes"' not in json.dumps(tools["get_book_details"].output_schema)
            assert tools["submit_download"].input_schema == tools["plan_download"].input_schema
            schema = tools["plan_download"].input_schema
            assert schema["$defs"]["Filters"]["additionalProperties"] is False
            assert schema["$defs"]["Filters"]["minProperties"] == 1
            assert len(schema["oneOf"]) == 2
            assert '"null"' not in json.dumps(schema)
            with pytest.raises(MCPError) as unknown:
                await client.call_tool(MARKER, {})
            assert unknown.value.code == -32602 and MARKER not in str(unknown.value)
            result = await client.call_tool("search_books", {"keyword": MARKER, MARKER: True})
            _payload(result, 41)
            assert not calls
            warned = _payload(await client.call_tool("search_books", {"keyword": "告警"}))
            assert [warning["code"] for warning in warned["warnings"]] == ["DEGRADED", "CALLBACK_DISABLED", "INSUFFICIENT"]
            assert all(warning["message"] for warning in warned["warnings"])
            clean = _payload(await client.call_tool("search_books", {"keyword": "正常", "page": 2}))
            assert clean["warnings"] == [] and clean["data"] == {"books": [], "page": 2, "count": 0, "total_pages": None}
            denied = _payload(await client.call_tool("search_books", {"keyword": "凭证"}), 21)
            assert denied["warnings"][0]["code"] == "SAVE_FAILED"
            assert all(text in denied["error"]["hint"] for text in ("停止服务", "kmdr login", "重启"))
            for kind, hint in (("BATCH_TOO_LARGE", "缩小"), ("TEMPORARILY_FULL", "稍后")):
                error = _payload(await client.call_tool("search_books", {"keyword": kind}), 47)["error"]
                assert (error["kind"], error["required"], error["available"]) == (kind, 5, 3)
                assert hint in error["hint"]
            for fault in ("异常", "额外输出"):
                _payload(await client.call_tool("search_books", {"keyword": fault}), 50)

    asyncio.run(exercise())


def test_explicit_extension_is_local_to_one_server():
    """新工具只需提供契约，额外定义不会自动暴露给另一服务。"""
    from mcp import MCPError

    from kmdr.frontend.mcp.protocol.contracts import ToolSpec
    from kmdr.frontend.mcp.protocol.inputs import Arguments
    from kmdr.frontend.mcp.protocol.results import Output, ToolResult
    from kmdr.frontend.mcp.tools.registry import builtins

    class Probe(Arguments):
        number: int

    class Answer(Output):
        value: int

    async def probe(ctx, args):
        return {"value": args.number + 1}

    spec = ToolSpec("probe", Probe, ToolResult[Answer], probe, "测试工具")
    with pytest.raises(ValueError, match="重复"):
        _server([spec, replace(spec, description="重名工具")])

    async def exercise():
        extended = _server((*builtins(), spec))
        assert [tool.name for tool in await extended.list_tools()] == [*TOOLS, "probe"]
        _payload(await extended.call_tool("probe", {"number": "1"}), 41)
        assert _payload(await extended.call_tool("probe", {"number": 1}))["data"] == {"value": 2}
        normal = _server(builtins())
        for name in ("login", "probe"):
            with pytest.raises(MCPError) as unknown:
                await normal.call_tool(name, {})
            assert unknown.value.code == -32602

    asyncio.run(exercise())


def test_invalid_arguments_do_not_dispatch():
    async def reject(ctx, args):
        pytest.fail("无效输入不应进入处理器")

    async def exercise():
        server = _with_handler(reject)
        invalid = {
            "search_books": [{}, {"keyword": "\t"}, *({"keyword": "书", "page": x} for x in (0, False, 1.0, "2", None))],
            "get_book_details": [{"book_url": 1}, {**BOOK, "volumes": True}],
            "search_volumes": [
                {**BOOK, **x}
                for x in ({"type": "unknown"}, {"keyword": " "}, {"keyword": None}, {"indices": [True]}, {"page_size": 101}, {"page_size": 0})
            ],
            "get_quota": [{"account": MARKER}],
            "get_progress": [{}, {"task_id": " "}, {"task_id": "a", "batch_id": "b"}, {"task_id": None, "batch_id": "b"}],
            "cancel_batch": [{"task_id": "1"}, {"batch_id": ""}],
        }
        for name in ("plan_download", "submit_download"):
            invalid[name] = [
                BOOK,
                {**BOOK, "volume_ids": [], "filters": {"type": "all"}},
                *({**BOOK, "volume_ids": x} for x in (None, [1], [" "], "01")),
                *({**BOOK, "filters": {"max_size_mb": x}} for x in (True, -1, "1", float("nan"), float("inf"))),
                *({**BOOK, "filters": x} for x in ({}, {"limit": 0}, {"indices": [2.0]}, {"type": None}, {"type": "all", MARKER: True})),
                *(
                    {**BOOK, "volume_ids": [], **x}
                    for x in ({"use_pool": 1}, {"vip": "true"}, {"format": "pdf"}, {"method": "auto"}, {"multipart": 1})
                ),
                *({**BOOK, "volume_ids": [], key: MARKER} for key in ("proxy", "callback", "retry", "dest", "plan", "cookie", "num_workers")),
            ]
        for name, cases in invalid.items():
            for arguments in cases:
                _payload(await server.call_tool(name, arguments), 41)

    asyncio.run(exercise())


def test_selection_defaults_and_cancellation():
    from kmdr.frontend.mcp.tools.downloads.schema import Download
    from kmdr.frontend.mcp.tools.queries.schema import SearchVolumes

    selection = Download(**BOOK, volume_ids=["01", "aB"])
    assert selection.volume_ids == ["01", "aB"] and selection.filters is None
    assert (selection.format, selection.method, selection.use_pool, selection.vip, selection.multipart) == (None, "refer", False, False, "auto")
    assert Download(**BOOK, volume_ids=[]).volume_ids == []
    filters = Download(**BOOK, filters={"indices": [], "max_size_mb": 0}).filters
    assert filters.indices == [] and filters.max_size_mb == 0 and filters.type is None
    browse = SearchVolumes(**BOOK)
    assert (browse.keyword, browse.type, browse.indices, browse.page, browse.page_size) == (None, "all", None, 1, 20)
    assert SearchVolumes(**BOOK, keyword="  番外  ").keyword == "番外"

    async def cancel(ctx, args):
        raise asyncio.CancelledError

    server = _with_handler(cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(server.call_tool("get_quota", {}))


def test_error_whitelist_and_nested_results():
    from kmdr.engine import BatchResult, BatchSnapshot, BatchState, BatchSummary, BusinessError, ErrorInfo, Notice, VolumeResult, VolumeState
    from kmdr.frontend.mcp.protocol.results import project_error, project_warnings
    from kmdr.frontend.mcp.tools.shared.snapshots import batch_data
    from kmdr.kmoe.models import VolInfo, VolumeType

    assert [item["code"] for item in project_warnings(Notice)] == [notice.name for notice in Notice]
    for code in (11, 21, 22, 23, 24, 41, 44, 46, 48, 49, 50, 51, 53):
        error = project_error(ErrorInfo(code, MARKER, MARKER, MARKER))
        assert error["code"] == code and error["diagnostic"] is None and MARKER not in json.dumps(error)
    assert project_error(BusinessError(53, diagnostic="BOOK_URL_INVALID"))["diagnostic"] == "BOOK_URL_INVALID"
    denied = project_error(ErrorInfo(51, MARKER, MARKER, "FILE_ORIGIN_DENIED"))
    assert denied == project_error(BusinessError(51, diagnostic="FILE_ORIGIN_DENIED"))
    assert denied["diagnostic"] == "FILE_ORIGIN_DENIED" and MARKER not in str(denied)
    assert "未授权" in denied["reason"] and "本机启动者" in denied["hint"] and "--allow-file-origin" in denied["hint"]
    for diagnostic in (None, "FILE_REQUEST_FAILED", "PART_REQUEST_FAILED", "PART_SIZE_MISMATCH", "FILE_IO_FAILED"):
        other = project_error(BusinessError(51, diagnostic=diagnostic))
        assert other == {"code": 51, "reason": "站点请求失败", "hint": None, "diagnostic": diagnostic}
    assert "不同的目标路径" not in project_error(BusinessError(48))["hint"]
    volume = VolInfo("07", MARKER, True, VolumeType.EXTRA, 1, "番外", 5, 1.5)
    failure = ErrorInfo(21, MARKER, MARKER, MARKER)
    failed = VolumeResult(volume, VolumeState.FAILED, "task", failure, warnings=(Notice.REFRESH_FAILED,))
    summary = BatchSummary(selected=1, failed=1)
    result = BatchResult("batch", BatchState.FAILED, (failed,), summary, first_failure=failure)
    snapshot = BatchSnapshot("batch", BatchState.FAILED, summary, result=result)

    async def progress(ctx, args):
        return batch_data(snapshot)

    server = _with_handler(progress)
    payload = _payload(asyncio.run(server.call_tool("get_progress", {"batch_id": "batch"})))
    terminal = payload["data"]["result"]
    assert "kmdr login" in terminal["first_failure"]["hint"]
    assert terminal["volumes"][0]["warnings"][0]["code"] == "REFRESH_FAILED"


def test_unexpected_paths_do_not_escape_projection():
    async def submit(ctx, args):
        return {
            "batch_id": None,
            "state": None,
            "summary": {"selected": 0, "completed": 0, "skipped": 0, "failed": 0, "cancelled": 0},
            "skipped": [],
            "tasks": [],
            "target_dir": path,
        }

    server = _with_handler(submit)
    for path in ("书名", "..", "../" + MARKER, "C:\\" + MARKER, "/" + MARKER):
        result = asyncio.run(server.call_tool("submit_download", {**BOOK, "volume_ids": []}))
        _payload(result, None if path == "书名" else 50)


def test_malformed_protocol_is_not_tool_error(service_args):
    import httpx2

    async def exercise():
        headers = {"Authorization": "Bearer " + "A" * 43, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        async with running(*service_args) as url, httpx2.AsyncClient(headers=headers, trust_env=False) as http:
            broken = await http.post(url, content=b'{"jsonrpc":')
            assert broken.json()["error"]["code"] == -32700
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"arguments": {"key": MARKER}}}
            malformed = await http.post(url, json=request)
            assert malformed.json()["error"]["code"] == -32602
            assert MARKER not in malformed.text
            request["params"]["name"] = MARKER
            unknown = await http.post(url, json=request)
            assert unknown.json()["error"]["code"] == -32602
            assert MARKER not in unknown.text

    asyncio.run(exercise())
