"""旧重试装饰器的行为现在由协议层、查询网关和本次镜像选择分别承担。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import aiohttp
import pytest

from kmdr import engine as api
from kmdr.engine._site import gateway as _gateway
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.engine._site.mirrors import select_site
from kmdr.kmoe.client import KmoeClient
from tests.offline_support import SITE


@pytest.fixture
def retry(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(_gateway, "sleep", sleep)
    session = MagicMock()
    response = session.request.return_value.__aenter__.return_value
    response.status = 200
    response.cookies = {}
    response.text = AsyncMock(return_value="<script>var user_level = 2;</script>")

    async def query():
        gateway = KmoeGateway(KmoeClient(session, SITE), request_slots=asyncio.Semaphore(1))
        return await gateway.account_for(credential=SimpleNamespace(cookies={}))

    return session.request, sleep, query


def test_success_on_first_try(retry):
    request, sleep, query = retry
    assert asyncio.run(query()).level == 2
    request.assert_called_once()
    sleep.assert_not_awaited()


def test_retry_on_transient_error_and_succeeds(retry):
    request, sleep, query = retry
    request.side_effect = [aiohttp.ClientConnectorError(MagicMock(), OSError("连接中断")) for _ in range(2)] + [request.return_value]
    assert asyncio.run(query()).level == 2
    assert request.call_count == 3
    assert sleep.await_args_list == [call(1), call(2)]


def test_fail_after_all_attempts(retry):
    request, sleep, query = retry
    request.side_effect = asyncio.TimeoutError()
    with pytest.raises(api.BusinessError) as failure:
        asyncio.run(query())
    assert failure.value.code == 51 and request.call_count == 3
    assert sleep.await_count == 2


def test_no_retry_on_non_retryable_status(retry):
    request, sleep, query = retry
    request.side_effect = aiohttp.ClientResponseError(history=(), request_info=MagicMock(), status=404, message="Not Found")
    with pytest.raises(api.BusinessError) as failure:
        asyncio.run(query())
    assert failure.value.code == 51
    request.assert_called_once()
    sleep.assert_not_awaited()


def test_exponential_backoff_delay(retry, monkeypatch):
    request, sleep, query = retry
    # 默认查询只重试两次；额外预算验证每一段延迟都被独立消费。
    monkeypatch.setattr(_gateway, "_QUERY_BACKOFF", (1, 2, 4))
    request.side_effect = aiohttp.ClientError("通信失败")
    with pytest.raises(api.BusinessError) as failure:
        asyncio.run(query())
    assert failure.value.code == 51 and request.call_count == 4
    assert sleep.await_args_list == [call(1), call(2), call(4)]


def test_base_url_switch_on_redirect():
    """跳转后改用探测成功的候选镜像，而非直接接受跳转提供的地址。"""
    session = MagicMock()
    session.request.return_value.__aenter__.side_effect = [
        SimpleNamespace(status=302, headers={"Location": "https://untrusted.invalid/login.php"}),
        SimpleNamespace(status=200),
    ]

    async def run():
        probe = KmoeGateway(KmoeClient(session, SITE), request_slots=asyncio.Semaphore(1))
        fallback = object()
        config = SimpleNamespace(base_url=SITE, confirmed_mirror_origin=None, effective_connection=lambda options: options)
        context = SimpleNamespace(config=AsyncMock(return_value=config), gateway=AsyncMock(side_effect=[probe, fallback]))
        selected = await select_site(context, api.ConnectionOptions())
        assert selected.gateway is fallback and selected.origin == "https://kxx.moe"
        assert [item.args[0] for item in context.gateway.await_args_list] == [SITE, selected.origin]
        assert [str(item.args[1].origin()) for item in session.request.call_args_list] == [SITE, selected.origin]
        assert all(not item.kwargs["allow_redirects"] and not item.kwargs.get("cookies") for item in session.request.call_args_list)

    asyncio.run(run())
