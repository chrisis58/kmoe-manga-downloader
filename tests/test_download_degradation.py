"""验证辅助流程失败时下载继续，核心数据损坏时仍明确报错。"""

import asyncio
from dataclasses import replace
from io import StringIO
from unittest.mock import AsyncMock, MagicMock, Mock
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest
from rich.console import Console

from kmdr import __version__
from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialSnapshot, CredentialStatus
from kmdr.engine._accounts.pool import CredentialPool
from kmdr.engine._config import store as _config
from kmdr.engine._config.store import _member, _record
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.engine._transfer import files as _transfer
from kmdr.engine._transfer.request import FileRequest
from kmdr.frontend.terminal.output import error_text, preview_text
from kmdr.kmoe.client import DownloadSource, KmoeClient
from kmdr.kmoe.errors import CommunicationError, ResponseParseError, SiteRejected
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType
from tests.callers.fixtures import credential, gateway, install_site, profile, store
from tests.offline_support import SITE, MockSite, mock_response

PROFILE = """
<script>var unrelated = 1;</script>
<script>
var is_vip = 0;
var user_level = 2;
</script>
<table><tr id="div_nickname_display"><td>昵称</td><td>测试用户</td></tr></table>
<div id="div_user_nor">Lv2 額度 : 每月 1 日 Lv2 每月額度 : 100 M 本月已用免費額度 : 10 M</div>
"""
BOOK_PAGE = '<font class="text_bglight_big">测试书籍</font><input name="bookid" value="1"><script>Kmoe.book("hash")</script>'
VOLUME_ROW = ["vol-id", "0", "0", "單行本", "1", "第一卷", "20", "", "", "", "", "10"]
BOOK = BookInfo("1", "测试书籍", "/c/1.htm", "", "", "")
VOLUME = VolInfo("vol-id", "无", False, VolumeType.VOLUME, 1, "第一卷", 20, 10.0)
DETAILS = api.BookDetails(BOOK, (VOLUME,))


def protocol(html="", data=None, *, status=200, headers=None):
    session = MagicMock()
    response = session.request.return_value.__aenter__.return_value
    response.status, response.headers, response.cookies = status, headers or {}, {}
    response.text = AsyncMock(return_value=html)
    response.json = AsyncMock(return_value=data)
    return KmoeClient(session, SITE), session


def test_status_reads_all_scripts():
    client, _ = protocol(PROFILE)
    cred = CredentialSnapshot({}).verified(asyncio.run(client.account(cookies={})))
    assert cred.level == 2 and cred.quota_known and cred.quota_remaining == 90


@pytest.mark.parametrize("html", ["<html>不完整页面</html>", PROFILE.replace("user_level = 2", "user_level = unknown")])
def test_optional_profile_fields_do_not_abort(html):
    async def run():
        client, _ = protocol(html)
        accounts, _ = store(login=CredentialSnapshot({"token": "test"}, "user"))
        site = KmoeGateway(client, request_slots=asyncio.Semaphore(1))
        result = await accounts.authenticate(api.AuthRequest(for_download=True), site)
        cred = accounts.snapshot(result.account)
        assert cred.cookies == {"token": "test"} and cred.status is CredentialStatus.ACTIVE
        if "不完整" in html:
            assert not cred.quota_known and cred.quota_remaining == 0
            assert result.verification is api.Verification.DEGRADED
            with pytest.raises(api.BusinessError) as failed:
                await accounts.status(accounts.current(), site)
            assert failed.value.code == 53
        else:
            assert result.verification is api.Verification.ONLINE and cred.quota_remaining == 90

    asyncio.run(run())


def test_login_redirect_still_fails():
    client, _ = protocol(status=302, headers={"Location": "/login.php"})
    with pytest.raises(SiteRejected) as error:
        asyncio.run(client.account(cookies={}))
    assert error.value.code == "COOKIE_EXPIRED"


@pytest.mark.parametrize("command", ["download", "status"])
@pytest.mark.parametrize("error", [aiohttp.ClientConnectionError("断线"), asyncio.TimeoutError(), SiteRejected("COOKIE_EXPIRED", "登录失效")])
def test_cookie_fallback_only_for_download_and_recoverable_errors(monkeypatch, tmp_path, command, error):
    client = install_site(monkeypatch, tmp_path, credential())
    protocol_client, session = protocol()
    session.request.side_effect = error
    client.account = protocol_client.account

    async def run():
        async with api.KmdrEngine() as engine:
            if command == "status":
                operation = engine.get(api.DefaultAccountManager).status(api.StatusRequest())
            else:
                operation = engine.get(api.DefaultAuthenticator).authenticate(api.AuthRequest(for_download=True))
            if command == "status" or isinstance(error, SiteRejected):
                with pytest.raises(api.BusinessError) as failure:
                    await operation
                assert failure.value.code == (21 if isinstance(error, SiteRejected) else 51)
            else:
                result = await operation
                assert result.verification is api.Verification.DEGRADED and not result.view.quota_known
                assert (await engine._context.accounts()).snapshot(result.account).cookies == credential().cookies

    asyncio.run(run())


def test_credential_save_failure_does_not_abort_authentication(monkeypatch, tmp_path):
    install_site(monkeypatch, tmp_path, credential())
    monkeypatch.setattr(_config, "_write", Mock(side_effect=OSError("只读目录")))

    async def run():
        async with api.KmdrEngine() as engine:
            result = await engine.get(api.DefaultAuthenticator).authenticate(api.AuthRequest(for_download=True))
            assert result.warnings == (api.Notice.SAVE_FAILED,) and result.verification is api.Verification.ONLINE
            assert (
                result.view.available_mb == 90
                and (await engine._context.accounts()).capture(result.account).credential.cookies == credential().cookies
            )

    asyncio.run(run())


def test_unknown_quota_survives_config_roundtrip_and_reservation():
    cred = _member(_record(credential(total=0, used=0, known=False)))
    assert not cred.quota_known
    accounts, _ = store(cred)
    pool = CredentialPool(accounts)
    (member,) = pool.members()
    handle = pool.reserve(member, 10)
    assert handle is not None and pool.available(member) is None
    handle.commit()
    assert pool.reserved(member) == 0
    assert accounts.snapshot(member).user_quota.unsynced_usage == 10


def test_old_config_defaults_to_known_quota():
    data = _record(credential())
    del data["quota_known"]
    assert _member(data).quota_known


def test_pool_refresh_updates_quota_certainty_and_vip_membership():
    async def run():
        accounts, _ = store(credential(total=0, used=0, known=False))
        (ref,) = accounts.members()
        client = gateway("user")
        for vip in (True, False):
            client.account_for.return_value = profile("user", vip=vip)
            assert await accounts.refresh_member(ref, client, needed=None, abort_batch=asyncio.Event()) == ()
            current = accounts.snapshot(ref)
            assert current.quota_known and (current.vip_quota is not None) is vip

    asyncio.run(run())


@pytest.mark.parametrize(
    "error", [ResponseParseError("PROFILE_RESPONSE_INVALID", "页面变化"), CommunicationError("断线"), SiteRejected("COOKIE_EXPIRED", "失效")]
)
def test_pool_refresh_only_invalidates_login_errors(monkeypatch, tmp_path, error):
    client = install_site(monkeypatch, tmp_path, credential())
    client.account.side_effect = error

    async def run():
        async with api.KmdrEngine() as engine:
            refreshed = await engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest())
            (view,) = refreshed.accounts
            assert view.status == ("invalid" if isinstance(error, SiteRejected) else "active")
            assert view.user_quota.total_mb == 100 and view.warnings == (api.Notice.REFRESH_FAILED,)

    asyncio.run(run())


async def failover(monkeypatch, tmp_path, *, known, rejected=False, save_error=False):
    first = credential("first", total=0, used=0, known=known)
    first = replace(first, user_quota=replace(first.user_quota, update_at=0))
    members = (first,) if save_error else (first, credential("second"))
    site = install_site(monkeypatch, tmp_path, *members)
    site.account.side_effect = ResponseParseError("PROFILE_RESPONSE_INVALID", "页面变化")
    attempts = []
    async with api.KmdrEngine() as engine:
        accounts = await engine._context.accounts()
        auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
        if save_error:
            monkeypatch.setattr(_config, "_write", Mock(side_effect=OSError("只读目录")))
            change = await accounts.update(api.UpdateAccountRequest("first", note="新备注"))
            assert change.warnings == (api.Notice.SAVE_FAILED,)

        async def transfer(self, task, context):
            attempts.append(accounts.snapshot(context.account).username)
            if rejected and attempts == ["first"]:
                raise api.BusinessError(22)
            context.confirm_usage()
            return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

        monkeypatch.setattr(api.DirectDownloader, "_download_volume", transfer)
        downloader = engine.get(api.FailoverDirectDownloader)
        plan = await downloader.plan(auth.account, DETAILS, api.VolumeSelection(), api.DownloadOptions(dest=str(tmp_path)))
        if not known:
            assert not plan.view.check.quota_known and not plan.view.check.insufficient
        if save_error:
            assert api.Notice.SAVE_FAILED in plan.view.warnings
        receipt = await downloader.submit(plan)
        result = await downloader.wait(receipt.batch_id)
        assert result.state is api.BatchState.SUCCEEDED and result.summary.completed == 1
        assert site.account.await_count > 0
        return attempts, accounts.snapshot(accounts.members()[0]).status


def test_refresh_failure_does_not_block_next_pool_candidate(monkeypatch, tmp_path):
    attempts, status = asyncio.run(failover(monkeypatch, tmp_path, known=True))
    assert attempts == ["second"] and status is CredentialStatus.ACTIVE


def test_server_quota_error_still_switches_accounts_when_refresh_fails(monkeypatch, tmp_path):
    attempts, status = asyncio.run(failover(monkeypatch, tmp_path, known=False, rejected=True))
    assert attempts == ["first", "second"] and status is CredentialStatus.QUOTA_EXCEEDED


def test_unknown_quota_and_pool_save_failure_do_not_block_download(monkeypatch, tmp_path):
    attempts, _ = asyncio.run(failover(monkeypatch, tmp_path, known=False, save_error=True))
    assert attempts == ["first"]


@pytest.mark.parametrize("value", ["", ' value=""'])
def test_missing_book_id_is_core_failure(value):
    client, _ = protocol(BOOK_PAGE.replace(' value="1"', value))
    with pytest.raises(ResponseParseError) as failure:
        asyncio.run(client.book_details(BOOK.url))
    assert failure.value.code == "BOOK_ID_VALUE_INVALID"


@pytest.mark.parametrize(
    "call", ['Kmoe.book("hash")', 'Kmoe.book( dispBook, "hash" );', "Kmoe.book(dispBook, 'hash')", 'Kmoe.book(dispBook, getHash("hash"))']
)
def test_book_hash_call_formats(call):
    client, session = protocol(BOOK_PAGE.replace('Kmoe.book("hash")', call), {"voldata": [VOLUME_ROW]})
    asyncio.run(client.book_details(BOOK.url))
    assert session.request.call_args.args[1].path_qs == "/data_book.php?h=hash"


def test_parse_error_suggests_prefilled_issue_link():
    text = error_text(api.BusinessError(53, diagnostic="BOOK_ID_VALUE_INVALID").info)
    assert "感谢" in text
    parsed = urlparse(text.splitlines()[-1])
    query = parse_qs(parsed.query)
    assert parsed.path.endswith("/issues/new")
    assert query["template"] == ["page_structure_change.yml"]
    assert "title" not in query
    assert query["app-version"] == [__version__]
    assert query["error-output"] == ["BOOK_ID_VALUE_INVALID"]


@pytest.mark.parametrize("data", [[], {}, {"voldata": "wrong"}, {"voldata": [["id"]]}, {"voldata": [VOLUME_ROW[:4] + ["bad"] + VOLUME_ROW[5:]]}])
def test_invalid_volume_data_is_core_failure(data):
    client, _ = protocol(BOOK_PAGE, data)
    with pytest.raises(ResponseParseError):
        asyncio.run(client.book_details(BOOK.url))


@pytest.mark.parametrize(
    ("field", "code"),
    [(0, "VOLUME_ID_INVALID"), (3, "VOLUME_TYPE_INVALID"), (4, "VOLUME_INDEX_INVALID"), (5, "VOLUME_NAME_INVALID"), (11, "VOLUME_SIZE_INVALID")],
)
def test_volume_diagnostics_identify_the_invalid_field(field, code):
    row = list(VOLUME_ROW)
    row[field] = ""
    client, _ = protocol(BOOK_PAGE, {"voldata": [row]})
    with pytest.raises(ResponseParseError) as exc_info:
        asyncio.run(client.book_details(BOOK.url))
    assert exc_info.value.code == code and f"字段 {field}" in str(exc_info.value)
    assert code in error_text(api.BusinessError(53, diagnostic=exc_info.value.code).info)


def test_quota_downgrade_warning_keeps_error_code():
    async def run():
        client, _ = protocol('<div id="div_user_nor">缺少额度区域</div>')
        accounts, _ = store(login=credential())
        site = KmoeGateway(client, request_slots=asyncio.Semaphore(1))
        result = await accounts.authenticate(api.AuthRequest(), site)
        assert not result.view.quota_known
        assert api.Notice.PROFILE_USER_TOTAL_MISSING in result.warnings

    asyncio.run(run())


@pytest.mark.parametrize("rows", [[], [VOLUME_ROW]])
def test_valid_volume_data_including_empty_list(rows):
    client, _ = protocol(BOOK_PAGE, {"voldata": rows})
    details = asyncio.run(client.book_details(BOOK.url))
    assert details.book.id == "1" and len(details.volumes) == len(rows)


def test_missing_volume_pages_does_not_abort_download():
    row = list(VOLUME_ROW)
    row[6] = None
    client, _ = protocol(BOOK_PAGE, {"voldata": [row]})
    details = asyncio.run(client.book_details(BOOK.url))
    assert details.volumes[0].pages == 0 and details.volumes[0].id == VOLUME_ROW[0]


def test_follow_list_keeps_books_with_missing_metadata_and_skips_bad_rows():
    html = (
        '<tr style="height:36px;"><td>1</td><td>坏链接</td></tr>'
        '<tr style="height:36px;"><td>2</td><td><a href="/c/1.htm">测试</a></td><td>作者</td><td>状态</td></tr>'
    )
    client, _ = protocol(html)
    (book,) = asyncio.run(client.followed(cookies={}))
    assert book.author == "作者" and book.last_update == ""


def test_unrecognized_follow_page_is_not_empty_list():
    client, _ = protocol("<html>错误页面</html>")
    with pytest.raises(ResponseParseError):
        asyncio.run(client.followed(cookies={}))


@pytest.mark.parametrize("multipart", [False, True])
def test_callback_failure_preserves_completed_file_without_retry(monkeypatch, tmp_path, multipart):
    url = SITE + "/book"
    target = tmp_path / "book.epub"
    site = MockSite({url: mock_response(b"book")})
    callback = Mock(side_effect=RuntimeError("回调失败"))
    probe = AsyncMock(side_effect=_transfer.RangeNotSupportedError())
    monkeypatch.setattr(_transfer, "_probe", probe)

    async def run():
        request = FileRequest(site, asyncio.Semaphore(1), DownloadSource(url))
        return await _transfer.download_file(request, str(target), multipart=multipart, callback=callback)

    assert asyncio.run(run()) == (api.Notice.CALLBACK_FAILED,)
    assert target.read_bytes() == b"book" and len(site.requests) == 1 and probe.await_count == int(multipart)
    callback.assert_called_once()


def test_profile_network_failure_still_reaches_main_download(monkeypatch, tmp_path):
    from kmdr.frontend.terminal.arguments import argument_parser
    from kmdr.frontend.terminal.commands import run

    site = install_site(monkeypatch, tmp_path, credential())
    site.account.side_effect = CommunicationError("断线")
    site.book_details = AsyncMock(return_value=DETAILS)
    attempts = []

    async def transfer(self, task, context):
        accounts = await self._context.accounts()
        attempts.append((accounts.snapshot(context.account), task.book, task.volume))
        return api.VolumeResult(task.volume, api.VolumeState.COMPLETED, task.task_id)

    monkeypatch.setattr(api.ReferViaDownloader, "_download_volume", transfer)
    args = argument_parser().parse_args(["--mode", "log", "download", "-l", BOOK.url, "-v", "all", "-d", str(tmp_path)])
    assert asyncio.run(run(args, console=Console(file=StringIO()))) == 0
    ((cred, book, volume),) = attempts
    assert cred.cookies == credential().cookies and not cred.quota_known
    assert book is BOOK and volume is VOLUME


def test_parse_error_keeps_numeric_terminal_status():
    async def run():
        client, _ = protocol(BOOK_PAGE.replace(' value="1"', ""))
        site = KmoeGateway(client, request_slots=asyncio.Semaphore(1))
        with pytest.raises(api.BusinessError) as failed:
            await site.book_details_for(BOOK.url)
        assert failed.value.code == 53
        text = error_text(failed.value.info)
        assert "53" in text and "BOOK_ID_VALUE_INVALID" in text

    asyncio.run(run())


def test_explain_download_supports_unknown_quota(monkeypatch, tmp_path):
    install_site(monkeypatch, tmp_path, credential(total=0, used=0, known=False))
    transfer = AsyncMock(side_effect=AssertionError("预览不应下载"))
    monkeypatch.setattr(api.DirectDownloader, "_download_volume", transfer)

    async def run():
        async with api.KmdrEngine() as engine:
            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            plan = await engine.get(api.DirectDownloader).plan(auth.account, DETAILS, api.VolumeSelection(), api.DownloadOptions(dest=str(tmp_path)))
            assert plan.view.check.available_mb is None and plan.view.estimate_mb == VOLUME.size
            assert "可用额度：未知" in preview_text(plan.view)

    asyncio.run(run())
    transfer.assert_not_awaited()


def test_pool_status_refresh_updates_unknown_quota_flag(monkeypatch, tmp_path):
    client = install_site(monkeypatch, tmp_path, credential())
    client.account.side_effect = [profile("user", total=None)]

    async def run():
        async with api.KmdrEngine() as engine:
            refreshed = await engine.get(api.DefaultAccountManager).refresh(api.AccountListRequest())
            assert not refreshed.accounts[0].quota_known and not refreshed.quota_known

    asyncio.run(run())
