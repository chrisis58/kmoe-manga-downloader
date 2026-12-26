"""通过真实回环客户端和受限引擎验证书目与配额；站点使用虚构的协议响应。"""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from jsonschema import validate
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from kmdr.kmoe._account import AccountProfile, RemoteAllowance
from kmdr.kmoe._pages import BookDetails, SearchPage, parse_search
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.models import BookInfo
from tests.mcp.support import running

_LINK = "/c/aZ90.htm"
_OTHER = "https://kxx.moe/m/c/B2.htm?from=search#volumes"
_COOKIES = {"site": "fixture-cookie"}


@pytest.fixture
def station(service_args, monkeypatch):
    config = Path.home() / ".kmdr"
    record = json.loads(config.read_bytes())
    member = {
        "username": "fixture-pool",
        "nickname": "fixture-other",
        "note": "fixture-note",
        "cookies": {"site": "fixture-other-cookie"},
        "level": 5,
        "user_quota": {"reset_day": 1, "total": 9000, "used": 2},
        "vip_quota": None,
        "order": 1,
    }
    record.update(username="fixture-user", cookie=_COOKIES, cred_pool=[member])
    config.write_text(json.dumps(record), encoding="ascii")
    state = SimpleNamespace(accounts=0, queries=[], details=[], ordinary=RemoteAllowance(8, 100, 25), vip=None)

    async def probe(*args, **kwargs):
        return "https://kxx.moe"

    async def account(self, *, cookies):
        state.accounts += 1
        assert cookies == _COOKIES
        warning = "PROFILE_USER_TOTAL_MISSING" if state.ordinary is None else None
        return AccountProfile("fixture-nick", 4, state.vip is not None, state.ordinary, state.vip, cookies, warning)

    async def search(self, keyword, page, *, cookies):
        assert cookies == _COOKIES
        state.queries.append((keyword, page))
        if keyword == "损坏":
            return parse_search("<html>fixture-broken</html>", page)
        if keyword == "空页":
            return SearchPage((), page, 0)
        url = "https://fixture-untrusted.example/c/B2.htm" if keyword == "越界" else _OTHER
        return SearchPage(
            (BookInfo("aZ90", "星港", _LINK, "甲", "连载", "2025-01", ("全彩",)), BookInfo("B2", "星港二", url, "乙", "完结", "")), page, 4
        )

    async def details(self, url, **kwargs):
        state.details.append(url)
        return BookDetails(BookInfo("aZ90", "星港", url, "甲", "连载", "2025-01"), ())

    async def followed(*args, **kwargs):
        pytest.fail("MCP 搜索不能读取关注列表")

    monkeypatch.setattr(KmoeClient, "probe_mirror", probe)
    monkeypatch.setattr(KmoeClient, "account", account)
    monkeypatch.setattr(KmoeClient, "search", search)
    monkeypatch.setattr(KmoeClient, "book_details", details)
    monkeypatch.setattr(KmoeClient, "followed", followed)
    return state


@asynccontextmanager
async def _client(service_args):
    async with running(*service_args) as url, httpx2.AsyncClient(headers={"Authorization": "Bearer " + "A" * 43}, trust_env=False) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


async def _call(client, name, arguments, code=None):
    result = await client.call_tool(name, arguments)
    assert "fixture-" not in result.model_dump_json()
    payload = result.structured_content
    assert json.loads(result.content[0].text) == payload
    if code is None:
        assert not result.is_error and payload["error"] is None
    else:
        assert result.is_error and payload["error"]["code"] == code and payload["data"] is None
    return payload


def test_search_books_without_detail_lookups(service_args, station):
    async def exercise():
        async with _client(service_args) as client:
            page = (await _call(client, "search_books", {"keyword": " 星港 ", "page": 2}))["data"]
            assert (page["count"], page["page"], page["total_pages"]) == (2, 2, 4)
            assert [item["url"] for item in page["books"]] == [_LINK, _OTHER]
            assert page["books"][0] == {
                "id": "aZ90",
                "url": _LINK,
                "name": "星港",
                "author": "甲",
                "status": "连载",
                "last_update": "2025-01",
                "tags": ["全彩"],
            }
            empty = await _call(client, "search_books", {"keyword": "空页"})
            assert empty["data"] == {"books": [], "page": 1, "total_pages": 0, "count": 0}
            assert station.queries == [("星港", 2), ("空页", 1)] and station.accounts == 2 and not station.details
            for item in page["books"]:
                await _call(client, "get_book_details", {"book_url": item["url"]})
            assert station.details == [_LINK, _OTHER]

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_search_errors_do_not_fall_back_to_followed_or_partial_results(service_args, station):
    async def exercise():
        async with _client(service_args) as client:
            for args in [{}, {"keyword": " "}, {"keyword": None}, *({"keyword": "星港", "page": p} for p in (0, -1, 1.5, True, "1"))]:
                await _call(client, "search_books", args, 41)
            assert not station.queries and not station.accounts
            for keyword, diagnostic in [("越界", "BOOK_URL_INVALID"), ("损坏", "SEARCH_RESPONSE_INVALID")]:
                error = await _call(client, "search_books", {"keyword": keyword}, 53)
                assert error["error"]["diagnostic"] == diagnostic
            assert station.queries == [("越界", 1), ("损坏", 1)] and not station.details

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_quota_checks_only_current_account_once_per_call(service_args, station):
    async def exercise():
        async with _client(service_args) as client:
            await _call(client, "get_quota", {"use_pool": True}, 41)
            assert not station.accounts
            station.vip = RemoteAllowance(12, 50, 10)
            known = await _call(client, "get_quota", {})
            assert station.accounts == 1 and known["data"] == {
                "status": "active",
                "quota_known": True,
                "available_mb": 115,
                "user_quota": {"remaining_mb": 75, "total_mb": 100, "used_mb": 25, "reset_day": 8},
                "vip_quota": {"remaining_mb": 40, "total_mb": 50, "used_mb": 10, "reset_day": 12},
            }
            station.vip, station.ordinary = None, RemoteAllowance(8, 100, 100)
            zero = (await _call(client, "get_quota", {}))["data"]
            assert station.accounts == 2 and zero["quota_known"] and zero["available_mb"] == 0
            assert zero["status"] == "quota_exceeded" and zero["vip_quota"] is None
            station.ordinary = None
            unknown = await _call(client, "get_quota", {})
            assert station.accounts == 3 and not unknown["data"]["quota_known"] and unknown["data"]["available_mb"] is None
            assert all(value is None for value in unknown["data"]["user_quota"].values())
            assert [warning["code"] for warning in unknown["warnings"]] == ["PROFILE_USER_TOTAL_MISSING"]
            assert not station.queries and not station.details

    asyncio.run(asyncio.wait_for(exercise(), 15))


def test_query_examples_match_discovery_and_results(service_args, station):
    document = Path(__file__).resolve().parents[3] / "docs" / "mcp-queries.md"
    examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", document.read_text(encoding="utf-8"), re.S)]
    assert [example["name"] for example in examples] == ["search_books", "get_book_details", "search_volumes", "get_quota"]

    async def exercise():
        async with _client(service_args) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for example in examples:
                tool = tools[example["name"]]
                assert tool.description and tool.input_schema["additionalProperties"] is False
                validate(example["arguments"], tool.input_schema)
                payload = await _call(client, tool.name, example["arguments"])
                validate(payload, tool.output_schema)
            assert station.details == [_LINK, _LINK] and station.accounts == 4

    asyncio.run(asyncio.wait_for(exercise(), 15))
