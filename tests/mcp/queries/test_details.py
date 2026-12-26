"""真实受限作用域与 MCP 调用，站点认证和列卷由内存样本代替。"""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

URL = "/c/aZ90.htm"
PRIVATE = "fictional-private"
QUERIES = ("get_book_details", "search_volumes")


@pytest.fixture
def site(service_args, monkeypatch):
    from kmdr import engine as api
    from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

    book = BookInfo("detail-id", "虚构书", URL, "甲、乙", "连载", "", ("冒险",), "地区甲", "中文", "第一段\n第二段")
    volumes = (
        VolInfo("01", PRIVATE, True, VolumeType.VOLUME, 9, "第九卷", 12, 1.5),
        VolInfo("Ab", PRIVATE, False, VolumeType.EXTRA, 4, "特別篇 X.Y", 6, 2.0),
        VolInfo("03", PRIVATE, False, VolumeType.SERIALIZED, 11, "第11–19话", 7, 3.0),
        VolInfo("04", PRIVATE, False, VolumeType.VOLUME, 1, "第一卷", 8, 4.0),
        VolInfo("aB", PRIVATE, True, VolumeType.EXTRA, 4, "特別篇 X.Y", 9, 5.0),
        VolInfo("06", PRIVATE, False, VolumeType.EXTRA, 8, "特別篇 XZY", 10, 6.0),
    )
    sample = SimpleNamespace(book=book, volumes=volumes, calls=[], error=None, service_args=service_args)

    async def authenticate(self, request):
        sample.calls.append(request)
        if sample.error == 21:
            raise api.BusinessError(21)
        return api.AuthResult(api.AccountRef(), api.Verification.ONLINE, api.AccountView(PRIVATE, "active", 50), (api.Notice.SAVE_FAILED,))

    async def list_details(self, request, auth):
        sample.calls.append(request)
        await auth()
        if sample.error:
            raise api.BusinessError(sample.error, diagnostic="VOLUME_LIST_INVALID")
        return api.BookDetails(replace(sample.book, url=request.url), sample.volumes, (api.Notice.SAVE_FAILED, api.Notice.INCOMPLETE_METADATA))

    monkeypatch.setattr(api.DefaultAuthenticator, "authenticate", authenticate)
    monkeypatch.setattr(api.DefaultLister, "list", list_details)
    return sample


@asynccontextmanager
async def _client(site):
    from unittest.mock import patch

    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from kmdr import engine as api
    from kmdr.engine._transfer.root import RestrictedRoot
    from tests.mcp.support import running

    async with running(*site.service_args) as url, httpx2.AsyncClient(headers={"Authorization": "Bearer " + "A" * 43}, trust_env=False) as http:
        # 启动后只允许取得这三个组件，不得读取下载文件、任务、配额或规划。
        get = api.KmdrEngine.get
        components = []

        def observe(engine, cls):
            components.append(cls)
            return get(engine, cls)

        with patch.object(api.KmdrEngine, "get", observe), patch.object(RestrictedRoot, "exists") as exists:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                yield client
            assert set(components) == {api.RestrictedAccess, api.DefaultAuthenticator, api.DefaultLister}
            exists.assert_not_called()


async def _call(client, tool, arguments, *, error=None):
    result = await client.call_tool(tool, arguments)
    assert PRIVATE not in result.model_dump_json()
    payload = result.structured_content
    assert payload == json.loads(result.content[0].text)
    if error is not None:
        assert result.is_error and payload["error"]["code"] == error and payload["data"] is None
        return payload["error"]
    assert not result.is_error and payload["error"] is None
    assert [warning["code"] for warning in payload["warnings"]] == ["SAVE_FAILED", "INCOMPLETE_METADATA"]
    return payload["data"]


def test_details_summary_and_missing_metadata(site):
    async def exercise():
        async with _client(site) as client:
            for extra in ({"volumes": True}, {"include_volumes": False}, {"page": 1}, {"keyword": "卷"}, {"type": "extra"}, {"id": "aZ90"}):
                await _call(client, "get_book_details", {"book_url": URL, **extra}, error=41)
            assert not site.calls
            data = await _call(client, "get_book_details", {"book_url": URL})
            assert data == {
                "book": {
                    "id": "detail-id",
                    "name": "虚构书",
                    "url": URL,
                    "author": "甲、乙",
                    "status": "连载",
                    "last_update": "",
                    "tags": ["冒险"],
                    "region": "地区甲",
                    "language": "中文",
                    "description": "第一段\n第二段",
                },
                "volume_summary": {
                    "total": 6,
                    "total_size_mb": 21.5,
                    "volume": {"count": 2, "first": "第九卷", "last": "第一卷"},
                    "extra": {"count": 3, "first": "特別篇 X.Y", "last": "特別篇 XZY"},
                    "serialized": {"count": 1, "first": "第11–19话", "last": "第11–19话"},
                },
            }
            site.book = replace(site.book, region="", language="", description="", status="", author="")
            site.volumes = site.volumes[:1]
            data = await _call(client, "get_book_details", {"book_url": URL})
            assert all(data["book"][key] == "" for key in ("author", "region", "language", "description", "status"))
            empty = {"count": 0, "first": None, "last": None}
            assert data["volume_summary"]["serialized"] == data["volume_summary"]["extra"] == empty
            site.volumes = ()
            data = await _call(client, "get_book_details", {"book_url": URL})
            assert data["volume_summary"] == {"total": 0, "total_size_mb": 0, "volume": empty, "extra": empty, "serialized": empty}

    asyncio.run(exercise())


def test_volume_filters_and_paging(site):
    async def exercise():
        async with _client(site) as client:

            async def page(**params):
                return await _call(client, "search_volumes", {"book_url": URL, **params})

            data = await page()
            assert (data["total"], data["page"], data["page_size"]) == (6, 1, 20)
            assert [row["id"] for row in data["volumes"]] == ["01", "Ab", "03", "04", "aB", "06"]
            assert data["volumes"][1] == {"id": "Ab", "type": "extra", "index": 4, "name": "特別篇 X.Y", "size_mb": 2.0, "pages": 6, "is_last": False}
            for params, total, ids in (
                ({"keyword": "  x.y "}, 2, ["Ab", "aB"]),
                ({"keyword": "特別", "indices": [8, 4, 4], "type": "extra", "page": 2, "page_size": 2}, 3, ["06"]),
                ({"type": "extra", "indices": [4], "page": 2, "page_size": 1}, 2, ["aB"]),
                ({"type": "extra", "indices": [4], "page": 3, "page_size": 1}, 2, []),
                ({"type": "serialized", "indices": [11]}, 1, ["03"]),
                ({"type": "serialized", "indices": [12]}, 0, []),
                ({"type": "volume", "keyword": "特別"}, 0, []),
                ({"type": "all", "indices": []}, 0, []),
                ({"keyword": ".*"}, 0, []),
            ):
                data = await page(**params)
                assert data["page"] == params.get("page", 1) and data["page_size"] == params.get("page_size", 20)
                assert data["total"] == total and [row["id"] for row in data["volumes"]] == ids
            site.calls.clear()
            for invalid in ({"keyword": " "}, {"page": 0}, {"page_size": 101}, {"type": "unknown"}, {"indices": [True]}, {"volume_ids": []}):
                await _call(client, "search_volumes", {"book_url": URL, **invalid}, error=41)
            assert not site.calls

    asyncio.run(exercise())


def test_shared_link_auth_and_error_boundaries(site):
    from kmdr.engine import AuthRequest, ListRequest

    async def exercise():
        async with _client(site) as client:
            for tool in QUERIES:
                for link in ("aZ90", "https://unknown.invalid" + URL, "https://fictional@kxx.moe" + URL, URL + "?key=" + PRIVATE, "/files/a.epub"):
                    await _call(client, tool, {"book_url": link}, error=41)
            assert not site.calls
            for link in (URL, "./m" + URL, "https://kxx.moe" + URL, "https://kxo.moe/m" + URL, "//KXO.MOE:443" + URL + "?from=search#volumes"):
                for tool in QUERIES:
                    data = await _call(client, tool, {"book_url": link})
                    if tool == "get_book_details":
                        assert data["book"]["url"] == link
                    assert site.calls == [AuthRequest(), ListRequest(link)]
                    site.calls.clear()
            for site.error in (21, 44, 53):
                for tool in QUERIES:
                    error = await _call(client, tool, {"book_url": URL}, error=site.error)
                    if site.error == 53:
                        assert error["diagnostic"] == "VOLUME_LIST_INVALID"
                    assert site.calls == ([AuthRequest()] if site.error == 21 else [AuthRequest(), ListRequest(URL)])
                    site.calls.clear()

    asyncio.run(exercise())
