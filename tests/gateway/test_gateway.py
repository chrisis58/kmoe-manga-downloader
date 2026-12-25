"""用替身核对 5.3 的调用边界；无真实凭证、站点或配置。"""

import asyncio
from dataclasses import asdict, dataclass, field
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest

from kmdr.engine._site.gateway import KmoeGateway, open_gateway
from kmdr.engine.errors import BusinessError
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, KmoeError, ResponseParseError, SiteRejected
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

KNOWN = BookInfo("1", "示例", "/c/1.htm", "作者", "", "")
VOLUME = VolInfo("2", "无", False, VolumeType.VOLUME, 1, "示例卷", 1, 1.0)
COOKIE = {"fixture": "secret-cookie"}
SECRET = "secret-password secret-cookie secret-auth https://fixture.invalid/file?secret-token=1"


@dataclass(frozen=True)
class Snapshot:
    """由调用方拥有，模拟账号存储提供的最小结构。"""

    cookies: MappingProxyType = field(repr=False)


CREDS = Snapshot(MappingProxyType(COOKIE.copy()))
EMPTY = Snapshot(MappingProxyType({}))


def notify():
    """用于验证原样转交，不在网关中调用。"""


@pytest.mark.parametrize("raw", [False, True], ids=["same-name", "raw"])
@pytest.mark.parametrize(
    ("name", "args", "kwargs"),
    [
        ("probe_mirror", ("https://fallback.invalid",), {"book_url": KNOWN.url, "timeout": 1.5}),
        ("login", (), {"username": "fixture", "password": "secret-password"}),
        ("search", ("示例",), {}),
        ("followed", (), {"cookies": COOKIE}),
        ("book_details", (KNOWN.url,), {"known_book": KNOWN, "cookies": COOKIE}),
        ("account", (), {"cookies": COOKIE}),
        ("refer_source", ("1",), {"volume": "2", "cookies": COOKIE, "vip": True, "on_response": notify}),
        ("direct_source", ("1", "2"), {"cookies": COOKIE, "book_format": "mobi"}),
    ],
)
def test_passthrough_keeps_original_arguments_results_and_errors(raw, name, args, kwargs):
    async def run():
        client = create_autospec(KmoeClient, instance=True)
        gateway = await open_gateway(client, request_slots=asyncio.Semaphore(1))
        surface = gateway.raw if raw else gateway
        method = getattr(client, name)
        result = object()
        method.return_value = result

        async def call():
            result = getattr(surface, name)(*args, **kwargs)
            return result if name == "direct_source" else await result

        assert await call() is result
        method.assert_called_once_with(*args, **kwargs)
        for passed, original in zip(method.call_args.args, args):
            assert passed is original
        for key, original in kwargs.items():
            assert method.call_args.kwargs[key] is original

        method.reset_mock()
        original_error = CommunicationError(SECRET)
        method.side_effect = original_error
        with pytest.raises(CommunicationError) as caught:
            await call()
        assert caught.value is original_error
        method.assert_called_once_with(*args, **kwargs)

    asyncio.run(run())


def test_raw_surface_is_read_only_and_factory_does_not_take_resource_ownership():
    async def run():
        client = Mock()
        client.aclose = AsyncMock()
        client.search = AsyncMock(return_value=object())
        gateway = await open_gateway(client, request_slots=asyncio.Semaphore(1))
        assert gateway.raw is gateway.raw
        with pytest.raises(AttributeError):
            gateway.raw = client
        with pytest.raises(AttributeError):
            gateway.raw.search = client.search
        assert not hasattr(gateway.raw, "close") and not hasattr(gateway.raw, "account_for")
        assert repr(gateway.raw) != repr(client)
        assert client.mock_calls == []
        await gateway.aclose()
        await gateway.aclose()
        client.aclose.assert_not_called()
        client.close.assert_not_called()
        assert await client.search("调用方仍可使用客户端") is client.search.return_value

    asyncio.run(run())


def test_enhancement_only_reads_explicit_snapshot_and_preserves_protocol_objects():
    async def run():
        client = create_autospec(KmoeClient, instance=True)
        gateway = KmoeGateway(client, request_slots=asyncio.Semaphore(1))
        reads = []

        class ReadOnly:
            @property
            def cookies(self):
                reads.append("cookies")
                return CREDS.cookies

            def refresh(self):
                pytest.fail("网关不得回调账号刷新")

        credential = ReadOnly()
        details = SimpleNamespace(book=KNOWN, volumes=(VOLUME,))
        client.book_details.return_value = details
        assert await gateway.book_details_for(KNOWN.url, known_book=KNOWN, credential=credential) is details
        assert details.book is KNOWN and details.volumes[0] is VOLUME
        client.book_details.assert_awaited_once_with(KNOWN.url, known_book=KNOWN, cookies=CREDS.cookies)
        detail_cookies = client.book_details.call_args.kwargs["cookies"]
        assert detail_cookies is not CREDS.cookies
        with pytest.raises(TypeError):
            detail_cookies["fixture"] = "not-writeable"

        assert await gateway.account_for(credential=credential) is client.account.return_value
        client.account.assert_awaited_once_with(cookies=CREDS.cookies)
        assert await gateway.followed_for(credential=credential) is client.followed.return_value
        client.followed.assert_awaited_once_with(cookies=CREDS.cookies)
        assert await gateway.refer_source_for("1", "2", credential=credential, book_format="mobi", vip=True, on_response=notify) is (
            client.refer_source.return_value
        )
        client.refer_source.assert_awaited_once_with("1", "2", cookies=CREDS.cookies, book_format="mobi", vip=True, on_response=notify)
        assert gateway.direct_source_for("1", "2", credential=credential) is client.direct_source.return_value
        client.direct_source.assert_called_once_with("1", "2", cookies=CREDS.cookies, book_format="epub", vip=False)
        assert reads == ["cookies"] * 5

        assert await gateway.login_checked("fixture", "secret-password") is client.login.return_value
        client.login.assert_awaited_once_with("fixture", "secret-password")
        assert client.account.await_count == 1  # 登录不暗中验证，其他操作也不自行查账号。
        assert await gateway.probe_mirror_checked("https://fallback.invalid", book_url=KNOWN.url) is client.probe_mirror.return_value
        client.probe_mirror.assert_awaited_once_with("https://fallback.invalid", book_url=KNOWN.url, timeout=2.0)

        for snapshot, expected in ((None, None), (EMPTY, {})):
            assert await gateway.search_for("示例", credential=snapshot) is client.search.return_value
            assert client.search.call_args.kwargs["cookies"] == expected
            assert await gateway.book_details_for(KNOWN.url, credential=snapshot) is details
            assert client.book_details.call_args.kwargs["cookies"] == expected
        assert client.search.await_count == 2 and client.book_details.await_count == 3

    asyncio.run(run())


@pytest.mark.parametrize(
    ("method", "checked", "args", "kwargs", "upstream", "expected", "diagnostic"),
    [
        ("probe_mirror", "probe_mirror_checked", (), {}, CommunicationError(SECRET), 11, None),
        ("login", "login_checked", ("fixture", "pw"), {}, SiteRejected("e400", SECRET), 21, None),
        ("login", "login_checked", ("fixture", "pw"), {}, ResponseParseError("LOGIN_CODE_INVALID", SECRET), 21, None),
        ("account", "account_for", (), {"credential": CREDS}, SiteRejected("COOKIE_EXPIRED", SECRET), 21, None),
        ("account", "account_for", (), {"credential": CREDS}, CommunicationError(SECRET, status=403), 51, None),
        ("search", "search_for", ("示例",), {}, ResponseParseError(SECRET, SECRET), 53, None),
        ("search", "search_for", ("示例",), {}, ResponseParseError("SEARCH_TEXT_INVALID", SECRET), 53, "SEARCH_TEXT_INVALID"),
        ("search", "search_for", ("示例",), {}, ResponseParseError("SEARCH_RESPONSE_INVALID", SECRET), 53, "SEARCH_RESPONSE_INVALID"),
        ("search", "search_for", ("示例",), {}, ResponseParseError("SEARCH_BOOK_NAME_MISSING", SECRET), 53, "SEARCH_BOOK_NAME_MISSING"),
        ("book_details", "book_details_for", (KNOWN.url,), {}, ResponseParseError("BOOK_HASH_MISSING", SECRET), 53, "BOOK_HASH_MISSING"),
        ("book_details", "book_details_for", (KNOWN.url,), {}, SiteRejected("BOOK_RESTRICTED", SECRET), 44, None),
        ("refer_source", "refer_source_for", ("1", "2"), {"credential": CREDS}, SiteRejected("QUOTA_EXCEEDED", SECRET), 22, None),
        ("refer_source", "refer_source_for", ("1", "2"), {"credential": CREDS}, SiteRejected(SECRET, SECRET), 51, None),
    ],
)
def test_enhanced_errors_map_without_disclosing_upstream(method, checked, args, kwargs, upstream, expected, diagnostic, caplog):
    async def run():
        upstream.__cause__ = RuntimeError(SECRET)
        client = create_autospec(KmoeClient, instance=True)
        operation = getattr(client, method)
        operation.side_effect = upstream
        gateway = KmoeGateway(client, request_slots=asyncio.Semaphore(1))
        with pytest.raises(BusinessError) as caught:
            await getattr(gateway, checked)(*args, **kwargs)
        failure = caught.value
        assert failure.code == expected and failure.diagnostic == diagnostic
        assert failure.__cause__ is None and failure.__context__ is None
        assert "secret-" not in repr((failure, vars(failure), asdict(failure.info), caplog.text))
        operation.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["same-name", "raw", "enhanced"])
@pytest.mark.parametrize("error_type", [asyncio.CancelledError, KmoeError])
def test_cancellation_and_unmapped_protocol_errors_propagate_original_object(mode, error_type):
    async def run():
        client = create_autospec(KmoeClient, instance=True)
        slots = asyncio.Semaphore(1)
        gateway = KmoeGateway(client, request_slots=slots)
        error = error_type("未映射")
        client.account.side_effect = error
        with pytest.raises(error_type) as caught:
            if mode == "enhanced":
                await gateway.account_for(credential=CREDS)
            else:
                target = gateway.raw if mode == "raw" else gateway
                await target.account(cookies=CREDS.cookies)
        assert caught.value is error
        client.account.assert_awaited_once_with(cookies=CREDS.cookies)
        assert not slots.locked()

    asyncio.run(run())


def test_raw_and_enhanced_requests_share_slots_across_gateways_and_release_on_cancel():
    async def run():
        entered, cancelled = asyncio.Event(), asyncio.Event()
        attempts = asyncio.Queue()

        class ObservedSlot(asyncio.Semaphore):
            async def acquire(self):
                attempts.put_nowait(asyncio.current_task().get_name())
                return await super().acquire()

        async def hold(*, cookies):
            assert cookies is CREDS.cookies
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        slots = ObservedSlot(1)
        client_a = create_autospec(KmoeClient, instance=True)
        client_a.account.side_effect = hold
        client_b = create_autospec(KmoeClient, instance=True)
        gateway_a = KmoeGateway(client_a, request_slots=slots)
        gateway_b = await open_gateway(client_b, request_slots=slots)
        tasks = []
        try:
            active = asyncio.create_task(gateway_a.raw.account(cookies=CREDS.cookies), name="raw")
            tasks.append(active)
            assert await asyncio.wait_for(attempts.get(), 2) == "raw"
            await asyncio.wait_for(entered.wait(), 2)
            abandoned = asyncio.create_task(gateway_b.search("排队后取消"), name="same-name")
            tasks.append(abandoned)
            assert await asyncio.wait_for(attempts.get(), 2) == "same-name"
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned

            original = {"fixture": "account-a"}
            snapshot = Snapshot(MappingProxyType(original))
            successor = asyncio.create_task(gateway_b.search_for("增强查询", credential=snapshot), name="enhanced")
            tasks.append(successor)
            assert await asyncio.wait_for(attempts.get(), 2) == "enhanced"
            original["fixture"] = "account-b"
            client_b.search.assert_not_awaited()
            assert gateway_b.direct_source_for("1", "2", credential=EMPTY) is client_b.direct_source.return_value
            assert attempts.empty()  # 无 I/O 的 Direct 没有阻塞在已占用的名额。

            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
            assert cancelled.is_set()
            assert await asyncio.wait_for(successor, 2) is client_b.search.return_value
            client_a.account.assert_awaited_once()
            client_b.search.assert_awaited_once_with("增强查询", 1, cookies={"fixture": "account-a"})
            assert not slots.locked()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(run())
