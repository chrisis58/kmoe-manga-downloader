"""通过协议预览真实计划：认证、详情和池刷新可执行，提交和文件请求均不得发生。"""

import asyncio
import json
from unittest.mock import Mock

import pytest

from kmdr.engine._runtime.context import EngineContext
from kmdr.engine._site import gateway
from kmdr.engine._transfer import files
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, SiteRejected
from tests.mcp.support import call, connect, running


@pytest.fixture(autouse=True)
def no_execution(monkeypatch):
    forbidden = Mock(side_effect=AssertionError("预览不得创建调度器、取源或传输"))
    monkeypatch.setattr(EngineContext, "downloads", forbidden)
    monkeypatch.setattr(KmoeClient, "refer_source", forbidden)
    monkeypatch.setattr(KmoeClient, "direct_source", forbidden)
    monkeypatch.setattr(files, "download_file", forbidden)
    yield
    forbidden.assert_not_called()


def test_estimate_excludes_existing_but_quota_check_includes_it(service_args, download_site):
    site = download_site
    site.balances["alpha"] = 6
    existing = site.target("02")
    existing.parent.mkdir()
    existing.write_bytes(b"existing")

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            result = await call(client, "plan_download", {"book_url": site.book.url, "filters": {"type": "all"}})
            data = result["data"]
            assert data["summary"] == {"selected": 3, "pending": 2, "skipped": 1}
            assert [volume["id"] for volume in data["selected"]] == ["01", "02", "03"]
            first, second, third = data["selected"]
            assert data["pending"] == [first, third] and data["skipped"] == [second]
            assert data["estimate_mb"] == 6
            assert data["check"] == {"required_mb": 9, "available_mb": 6, "quota_known": True, "insufficient": True}
            assert [notice["code"] for notice in result["warnings"]] == ["INSUFFICIENT"]
            assert data["target_dir"] == site.book.name and data["book"]["url"] == site.book.url
            assert (data["format"], data["method"], data["use_pool"]) == ("epub", "refer", False)
            assert not {"batch_id", "tasks", "plan"}.intersection(data)
            assert all(value not in str(result) for value in ("fixture-private", "alpha", "beta", existing.parent.parent.name))
            assert site.profiles == ["alpha"] and site.pages == [site.book.url]

    asyncio.run(asyncio.wait_for(exercise(), 15))
    assert list(existing.parent.iterdir()) == [existing] and existing.read_bytes() == b"existing"


def test_pool_preview_refreshes_stale_member_without_charging(service_args, download_site):
    site = download_site
    config = json.loads(site.config.read_bytes())
    config["cred_pool"][1]["user_quota"]["update_at"] = 1
    site.config.write_text(json.dumps(config), encoding="ascii")
    site.balances.update(alpha=3, beta=7)

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            args = {"book_url": site.book.url, "volume_ids": ["03"], "method": "direct"}
            pooled = await call(client, "plan_download", {**args, "use_pool": True})
            assert site.profiles == ["alpha", "beta"] and not pooled["warnings"]
            data = pooled["data"]
            assert data["method"] == "direct" and data["use_pool"] and data["estimate_mb"] == 4
            assert data["check"] == {"required_mb": 4, "available_mb": 10, "quota_known": True, "insufficient": False}
            assert "alpha" not in str(pooled) and "beta" not in str(pooled)
            single = await call(client, "plan_download", args)
            assert single["data"]["check"]["available_mb"] == 3 and single["data"]["check"]["insufficient"]
            assert site.profiles == ["alpha", "beta", "alpha"] and site.pages == [site.book.url] * 2

    asyncio.run(asyncio.wait_for(exercise(), 15))
    quotas = [member["user_quota"] for member in json.loads(site.config.read_bytes())["cred_pool"]]
    assert [quota["total"] for quota in quotas] == [3, 7] and quotas[1]["update_at"] > 1
    assert all(not quota.get("unsynced_usage") for quota in quotas)
    assert not site.target("03").parent.exists()


def test_only_download_preparation_can_degrade(service_args, download_site, monkeypatch):
    site = download_site

    async def unavailable(self, *, cookies):
        site.profiles.append(cookies["sid"])
        raise CommunicationError("fixture-private", status=503)

    async def expired(self, *, cookies):
        raise SiteRejected("COOKIE_EXPIRED", "fixture-private")

    monkeypatch.setattr(gateway, "_QUERY_BACKOFF", ())
    monkeypatch.setattr(KmoeClient, "account", unavailable)

    async def exercise():
        async with running(*service_args) as url, connect(url) as client:
            args = {"book_url": site.book.url, "volume_ids": ["01"]}
            preview = await call(client, "plan_download", args)
            assert preview["data"]["check"] == {"required_mb": 2, "available_mb": None, "quota_known": False, "insufficient": False}
            assert [notice["code"] for notice in preview["warnings"]] == ["DEGRADED"]
            quota = await call(client, "get_quota", {}, error=51)
            details = await call(client, "get_book_details", {"book_url": site.book.url}, error=51)
            assert site.profiles == ["alpha"] * 3 and not quota["warnings"] and not details["warnings"]
            monkeypatch.setattr(KmoeClient, "account", expired)
            denied = await call(client, "plan_download", args, error=21)
            assert not denied["warnings"] and site.pages == [site.book.url]
            assert "fixture-private" not in str((preview, quota, details, denied))

    asyncio.run(asyncio.wait_for(exercise(), 15))
