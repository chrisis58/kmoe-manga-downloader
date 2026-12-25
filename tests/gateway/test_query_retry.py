"""公开组件 → 真实网关和协议 → 内存站点；故障与时钟均可控。"""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError, ClientHttpProxyError, ClientResponseError

from kmdr import engine as api
from kmdr.engine._config.store import ConfigStore
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site import gateway as _gateway
from kmdr.engine._site.connection import Connection
from kmdr.engine._site.gateway import KmoeGateway, _TransientCommunicationError
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import CommunicationError, SiteRejected

SITE = "https://kxx.moe"  # 内存站点模拟内置镜像，认证/保存计数不包含设置镜像。
BOOK_URL = "/c/b1.htm"
LOGIN, ACCOUNT, FOLLOW, BOOK, VOLUMES = "/login_act.php", "/my.php", "/myfollow.php", BOOK_URL, "/data_book.php"
REFER = "/getdownurl.php"
BOOK_HTML = '<font class="text_bglight_big">示例</font><input name="bookid" value="b1"><script>Kmoe.book("hash")</script>'
RESTRICTED_HTML = '<font class="text_bglight_big">為符合要求，此書內容已屏蔽</font>'
PROFILE_HTML = '<script>var user_level=2;</script><div id="div_user_nor"></div>'
FOLLOW_HTML = '<tr style="height:36px;"><td></td><td>書名</td></tr>'
VOLUME_JSON = {"voldata": [["v1", "0", "0", "單行本", "1", "示例卷", "1", "", "", "", "", "1"]]}
LOCATIONS = (LOGIN, ACCOUNT, FOLLOW, BOOK, VOLUMES)
TRANSIENT = (408, 429, 500, 502, 503, 504, "timeout", "connection")


class Response:
    def __init__(self, *, status=200, html="", data=None, cookie=None, headers=None):
        self.status = status
        self.headers = headers or {}
        self.cookies = SimpleCookie({"fixture": cookie} if cookie is not None else {})
        self._html = html
        self._data = data

    async def text(self):
        return self._html

    async def json(self, *, content_type):
        assert content_type is None
        return self._data


def _reply(path):
    if path == LOGIN:
        return Response(data={"msgid": "m100"}, cookie="issued")
    if path == ACCOUNT:
        return Response(html=PROFILE_HTML, cookie="renewed")
    if path == FOLLOW:
        return Response(html=FOLLOW_HTML)
    if path == BOOK:
        return Response(html=BOOK_HTML, cookie="visit")
    if path == VOLUMES:
        return Response(data=VOLUME_JSON)
    if path == REFER:
        return Response(data={"code": 200, "url": "/fixture.epub"})
    if path.startswith("/l/"):
        return Response(html='<script>disp_divpage("page", "term", "1");</script>')
    assert path == "/login.php"
    return Response()


class MemorySite:
    def __init__(self, failures=()):
        self.failures = list(failures)
        self.calls = []
        self.slots = None
        self.closed = False
        self.in_response = 0

    @asynccontextmanager
    async def request(self, method, url, **options):
        assert not self.closed and self.slots is not None and not options["allow_redirects"]
        path = url.path
        self.calls.append((method, path, options.get("cookies")))
        if self.failures and path == self.failures[0][0]:
            _, failure = self.failures.pop(0)
            if failure == "timeout":
                raise asyncio.TimeoutError("fixture upstream message")
            if failure == "connection":
                raise ClientConnectionError("fixture upstream message")
            if isinstance(failure, BaseException):
                raise failure
            response = failure if isinstance(failure, Response) else Response(status=failure)
        else:
            response = _reply(path)
        self.in_response += 1
        try:
            yield response
        finally:
            self.in_response -= 1

    def counts(self):
        return Counter(path for _, path, _ in self.calls)

    async def close(self):
        self.closed = True


@pytest.fixture
def install(monkeypatch, tmp_path):
    path = tmp_path / "retry-config.json"
    path.write_text(json.dumps({"base_url": SITE}), encoding="ascii")
    monkeypatch.setattr(_exclusive, "_config_path", lambda: path)

    def set_up(failures, sleep_hook=None):
        site = MemorySite(failures)
        delays, saves = [], []

        async def open_memory(cls, origin, options, request_slots, *, before_credentials):
            assert origin == SITE
            site.slots = request_slots
            client = KmoeClient(site, origin, before_credentials=before_credentials)
            return Connection(site, KmoeGateway(client, request_slots=request_slots))

        async def sleep(seconds):
            assert site.in_response == 0
            delays.append(seconds)
            if sleep_hook is not None:
                await sleep_hook(seconds)

        original = ConfigStore.save

        async def save(config):
            saves.append(True)
            return await original(config)

        monkeypatch.setattr(Connection, "open", classmethod(open_memory))
        monkeypatch.setattr(_gateway, "sleep", sleep, raising=False)
        monkeypatch.setattr(ConfigStore, "save", save)
        return site, delays, saves

    return set_up


async def _operation(engine, location):
    if location in {BOOK, VOLUMES}:
        details = await engine.get(api.DefaultLister).list(api.ListRequest(BOOK_URL))
        assert details.volumes[0].id == "v1"
        return
    authenticator = engine.get(api.DefaultAuthenticator)
    async with api.shared_auth(authenticator, api.AuthRequest("fixture", "fiction")) as auth:
        if location == FOLLOW:
            catalog = await engine.get(api.DefaultCataloger).catalog(api.CatalogRequest(), auth)
            assert catalog.books == ()
        first, second = await asyncio.gather(auth(), auth())
        assert first is second and first.verification is api.Verification.ONLINE


@pytest.mark.parametrize("failure", TRANSIENT)
@pytest.mark.parametrize("location", LOCATIONS)
def test_first_transient_failure_recovers_through_public_queries(install, location, failure):
    site, delays, saves = install([(location, failure)])

    async def run():
        async with api.KmdrEngine() as engine:
            await _operation(engine, location)

    asyncio.run(run())
    assert delays == [1] and site.in_response == 0 and site.closed
    observed = site.counts()
    assert observed[location] == 2 and not site.failures
    if location in {LOGIN, ACCOUNT, FOLLOW}:
        assert observed[LOGIN] == (2 if location == LOGIN else 1) and observed[ACCOUNT] == (2 if location == ACCOUNT else 1)
        assert saves == [True]
    else:
        # 旧详情重试的边界是整个两跳查询；只给这一个总预算，不在内部再次嵌套。
        assert observed[BOOK] == 2 and observed[VOLUMES] == (2 if location == VOLUMES else 1) and saves == []


@pytest.mark.parametrize("location", LOCATIONS)
def test_retry_budget_exhaustion_keeps_last_failure_and_never_repeats_save(install, monkeypatch, location):
    site, delays, saves = install([(location, 408), (location, "timeout"), (location, 503)])
    original = _gateway._business_error
    classified = []

    def convert(error, **kwargs):
        if isinstance(error, CommunicationError):
            classified.append(error.status)
        return original(error, **kwargs)

    monkeypatch.setattr(_gateway, "_business_error", convert)

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as caught:
                await _operation(engine, location)
            assert caught.value.code == 51 and caught.value.__cause__ is caught.value.__context__ is None

    asyncio.run(run())
    assert delays == [1, 2] and classified == [503] and site.counts()[location] == 3 and not site.failures
    assert site.counts()[LOGIN] == (3 if location == LOGIN else 1 if location in {ACCOUNT, FOLLOW} else 0)
    assert saves == ([True] if location == FOLLOW else [])


@pytest.mark.parametrize("location", LOCATIONS)
def test_404_is_not_a_retryable_communication_error(install, location):
    site, delays, _ = install([(location, 404)])

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as caught:
                await _operation(engine, location)
            assert caught.value.code == 51

    asyncio.run(run())
    assert delays == [] and site.counts()[location] == 1


@pytest.mark.parametrize(
    ("failures", "expected", "transient"),
    [
        (("timeout",) * 3, 51, True),
        ((503,) * 3, 51, True),
        (("connection", 503, "connection"), 51, True),
        ((503, "timeout", 404), 51, False),
        ((401,), 51, False),
        ((403,), 51, False),
        ((503, Response(status=302, headers={"Location": "/other?hint=fixture-secret"})), 51, False),
        ((503, Response(status=302, headers={"Location": "/login.php"})), 21, False),
        ((503, SiteRejected("UNKNOWN_REJECTION", "fixture-secret")), 51, False),
        ((api.BusinessError(51),), 51, False),
        ((503, Response(html="<html>fixture-secret</html>")), 53, False),
    ],
    ids=["timeouts", "503", "connection", "last-404", "401", "403", "non-login-redirect", "expired", "rejected", "plain-51", "parse"],
)
def test_profile_marks_only_final_transient_communication_failure(install, failures, expected, transient):
    site, delays, saves = install([(ACCOUNT, failure) for failure in failures])
    credential = SimpleNamespace(cookies={"fixture": "fixture-secret"})

    async def run():
        site.slots = asyncio.Semaphore(1)
        gateway = KmoeGateway(KmoeClient(site, SITE), request_slots=site.slots)
        with pytest.raises(api.BusinessError) as caught:
            await gateway.account_for(credential=credential)
        actual = caught.value
        plain = api.BusinessError(expected)
        assert type(actual) is (_TransientCommunicationError if transient else api.BusinessError)
        assert actual.info == plain.info and str(actual) == str(plain) and vars(actual) == vars(plain)
        assert actual.__cause__ is actual.__context__ is None and not hasattr(actual, "status")
        assert "fixture-secret" not in repr(actual) and "upstream" not in repr(actual)
        assert not site.slots.locked()

    asyncio.run(run())
    assert site.counts()[ACCOUNT] == len(failures) and delays == [1, 2][: len(failures) - 1] and saves == []


def _session_http_exception(kind, status):
    error_type = ClientHttpProxyError if kind == "proxy" else ClientResponseError
    return error_type(
        SimpleNamespace(real_url="http://fixture.invalid/?name=fixture-secret-url"),
        (),
        status=status,
        message="fixture-secret-message",
        headers={"Proxy-Authorization": "fixture-secret-header"},
    )


@pytest.mark.parametrize(
    ("sequence", "expected_delays", "transient"),
    [
        ((("proxy", 403),), [], False),
        ((("proxy", 407),), [], False),
        ((503, ("proxy", 407)), [1], False),
        ((503, 503, ("proxy", 407)), [1, 2], False),
        ((("proxy", 503),) * 3, [1, 2], True),
        ((("proxy", 0), "timeout", ("proxy", 0)), [1, 2], True),
        ((("response", 403),), [], False),
        ((("response", 503), 503, ("response", 503)), [1, 2], True),
        ((407,), [], False),
        ((503, "cancel"), [1], False),
    ],
    ids=[
        "proxy-403",
        "proxy-407",
        "one-then-407",
        "two-then-407",
        "proxy-503-exhausted",
        "zero-and-timeout",
        "raised-http-403",
        "raised-http-503",
        "ordinary-response-407",
        "cancel",
    ],
)
def test_profile_proxy_or_raised_http_status_uses_existing_budget_and_safe_mapping(install, sequence, expected_delays, transient):
    cancel = asyncio.CancelledError("fixture cancellation")
    site, delays, _ = install(
        [(ACCOUNT, _session_http_exception(*item) if isinstance(item, tuple) else cancel if item == "cancel" else item) for item in sequence]
    )

    async def run():
        site.slots = asyncio.Semaphore(1)
        gateway = KmoeGateway(KmoeClient(site, SITE), request_slots=site.slots)
        cancellation = sequence[-1] == "cancel"
        with pytest.raises(asyncio.CancelledError if cancellation else api.BusinessError) as caught:
            await gateway.account_for(credential=SimpleNamespace(cookies={"fixture": "fixture-secret-cookie"}))
        actual = caught.value
        assert not site.slots.locked()
        if cancellation:
            assert actual is cancel
        else:
            generic = api.BusinessError(51)
            assert type(actual) is (_TransientCommunicationError if transient else api.BusinessError)
            assert actual.info == generic.info and vars(actual) == vars(generic)
            assert actual.__context__ is actual.__cause__ is None and "fixture-secret" not in repr(actual)

    asyncio.run(run())
    assert site.counts()[ACCOUNT] == len(sequence) and not site.failures and delays == expected_delays


@pytest.mark.parametrize("surface", ["same-name", "raw"])
def test_gateway_proxy_error_raw_surfaces_keep_status_without_retry(install, surface):
    proxy_error = _session_http_exception("proxy", 407)
    site, delays, _ = install([(ACCOUNT, proxy_error)])

    async def run():
        site.slots = asyncio.Semaphore(1)
        gateway = KmoeGateway(KmoeClient(site, SITE), request_slots=site.slots)
        call = gateway.account if surface == "same-name" else gateway.raw.account
        with pytest.raises(CommunicationError) as caught:
            await call(cookies={"fixture": "fiction"})
        assert caught.value.status == 407 and caught.value.__cause__ is proxy_error

    asyncio.run(run())
    assert site.counts()[ACCOUNT] == 1 and delays == []


def test_mirror_error_keeps_plain_code_11_and_private_type_is_not_exported(install):
    site, delays, _ = install([("/login.php", 503)])

    async def run():
        site.slots = asyncio.Semaphore(1)
        gateway = KmoeGateway(KmoeClient(site, SITE), request_slots=site.slots)
        with pytest.raises(api.BusinessError) as caught:
            await gateway.probe_mirror_checked()
        assert type(caught.value) is api.BusinessError and caught.value.info == api.BusinessError(11).info

    asyncio.run(run())
    assert site.counts()["/login.php"] == 1 and delays == []
    assert "_TransientCommunicationError" not in api.__all__ and not hasattr(api, "_TransientCommunicationError")


@pytest.mark.parametrize(
    ("location", "failure", "code"),
    [
        (LOGIN, Response(data={"msgid": "e400"}), 21),
        (ACCOUNT, Response(status=302, headers={"Location": "/login.php"}), 21),
        (FOLLOW, Response(html="<html>无列表</html>"), 53),
        (BOOK, Response(html='<font class="text_bglight_big">為符合要求，此書內容已屏蔽</font>'), 44),
        (VOLUMES, Response(data={"voldata": "bad"}), 53),
    ],
)
def test_business_rejection_and_parse_error_are_not_retried(install, location, failure, code):
    site, delays, _ = install([(location, failure)])

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as caught:
                await _operation(engine, location)
            assert caught.value.code == code

    asyncio.run(run())
    assert delays == [] and site.counts()[location] == 1


def test_book_and_volume_failures_use_one_shared_budget(install):
    site, delays, _ = install([(BOOK, 503), (VOLUMES, 502), (VOLUMES, 504)])

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(api.BusinessError) as failure:
                await _operation(engine, BOOK)
            assert failure.value.code == 51

    asyncio.run(run())
    assert delays == [1, 2] and not site.failures
    assert [path for _, path, _ in site.calls if path != "/login.php"] == [BOOK, BOOK, VOLUMES, BOOK, VOLUMES]


@pytest.mark.parametrize(
    ("sequence", "error_code", "requests", "backoff"),
    [
        ([(BOOK, 503), (BOOK, 503), (BOOK, "restricted"), (BOOK, 503), (BOOK, 503), (BOOK, 503)], 51, (4, 0), [1, 2]),
        ([(BOOK, 503), (BOOK, "restricted"), (BOOK, 503)], None, (4, 1), [1, 2]),
        ([(BOOK, "restricted"), (BOOK, 503), (BOOK, 503)], None, (4, 1), [1, 2]),
        ([(VOLUMES, 503), (BOOK, "restricted"), (VOLUMES, 502)], None, (4, 3), [1, 2]),
        ([(BOOK, 503), (BOOK, 503), (BOOK, "restricted")], None, (4, 1), [1, 2]),
        ([(BOOK, "restricted"), (BOOK, "restricted")], 44, (2, 0), []),
    ],
    ids=["spent-two", "spent-one", "spent-zero", "mixed-volume-hops", "switch-with-no-budget", "still-restricted"],
)
def test_detail_identity_switch_keeps_operation_budget(install, sequence, error_code, requests, backoff):
    site, delays, saves = install([(path, Response(html=RESTRICTED_HTML) if result == "restricted" else result) for path, result in sequence])

    async def run():
        async with api.KmdrEngine() as engine:
            authenticator = engine.get(api.DefaultAuthenticator)
            async with api.shared_auth(authenticator, api.AuthRequest("fixture", "fiction")) as auth:
                try:
                    detail = await engine.get(api.DefaultLister).list(api.ListRequest(BOOK_URL), auth)
                except api.BusinessError as caught:
                    assert caught.__cause__ is caught.__context__ is None
                    return caught.code
                assert detail.volumes[0].id == "v1"
                return None

    outcome = asyncio.run(run())
    hits = site.counts()
    assert (outcome, (hits[BOOK], hits[VOLUMES]), delays) == (error_code, requests, backoff)
    assert hits[LOGIN] == hits[ACCOUNT] == 1 and saves == [True]
    identity = [cookies for _, path, cookies in site.calls if path == BOOK]
    anonymous = next(n for n, cookies in enumerate(identity) if cookies is not None)
    assert all(cookies == {"fixture": "renewed"} for cookies in identity[anonymous:])
    if error_code == 51:  # 耗尽样本中后两个响应不应被请求。
        assert site.failures == [(BOOK, 503), (BOOK, 503)]
    else:
        assert not site.failures


def test_detail_switch_cancels_during_remaining_backoff(install):
    async def run():
        reached, release = asyncio.Event(), asyncio.Event()

        async def hold_second(seconds):
            if len(delays) == 2:
                reached.set()
                await release.wait()

        site, delays, saves = install([(BOOK, 503), (BOOK, Response(html=RESTRICTED_HTML)), (BOOK, 503)], sleep_hook=hold_second)
        async with api.KmdrEngine() as engine:
            async with api.shared_auth(engine.get(api.DefaultAuthenticator), api.AuthRequest("fixture", "fiction")) as auth:
                lister = engine.get(api.DefaultLister)
                query = asyncio.create_task(lister.list(api.ListRequest(BOOK_URL), auth))
                try:
                    await asyncio.wait_for(reached.wait(), 2)
                    assert site.in_response == 0
                    query.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await query
                finally:
                    release.set()
                    if not query.done():
                        query.cancel()
                        await asyncio.gather(query, return_exceptions=True)
        assert delays == [1, 2] and saves == [True]
        assert (site.counts()[BOOK], site.counts()[VOLUMES]) == (3, 0)

    asyncio.run(run())


def test_detail_exhaustion_does_not_spend_login_or_account_budget(install):
    site, delays, saves = install([(BOOK, 503), (BOOK, 503), (BOOK, Response(html=RESTRICTED_HTML)), (LOGIN, 503), (ACCOUNT, 429), (BOOK, 503)])
    auth_calls = []

    async def run():
        async with api.KmdrEngine() as engine:
            authenticator = engine.get(api.DefaultAuthenticator)

            async def auth():
                auth_calls.append(True)
                return await authenticator.authenticate(api.AuthRequest("fixture", "fiction"))

            with pytest.raises(api.BusinessError) as failed:
                await engine.get(api.DefaultLister).list(api.ListRequest(BOOK_URL), auth)
            assert failed.value.code == 51

    asyncio.run(run())
    hits = site.counts()
    assert (hits[BOOK], hits[VOLUMES], hits[LOGIN], hits[ACCOUNT]) == (4, 0, 2, 2)
    assert delays == [1, 2, 1, 1] and auth_calls == saves == [True]


def test_interleaved_details_on_same_gateway_never_share_retry_budget(install):
    async def run():
        paused, release = asyncio.Event(), asyncio.Event()
        by_query = {"first": [], "second": []}

        async def pause_first(seconds):
            name = asyncio.current_task().get_name()
            by_query[name].append(seconds)
            if name == "first" and not paused.is_set():
                paused.set()
                await release.wait()

        blocked = Response(html=RESTRICTED_HTML)
        script = [(BOOK, 503), (BOOK, 503), (BOOK, blocked), (BOOK, 503), (BOOK, _reply(BOOK)), (BOOK, blocked), (BOOK, 503)]
        site, delays, saves = install(script, sleep_hook=pause_first)
        async with api.KmdrEngine() as engine:
            async with api.shared_auth(engine.get(api.DefaultAuthenticator), api.AuthRequest("fixture", "fiction")) as auth:
                lister = engine.get(api.DefaultLister)
                request = api.ListRequest(BOOK_URL)
                first = asyncio.create_task(lister.list(request, auth), name="first")
                queries = [first]
                try:
                    await asyncio.wait_for(paused.wait(), 2)
                    second = asyncio.create_task(lister.list(request, auth), name="second")
                    queries.append(second)
                    assert (await asyncio.wait_for(second, 2)).volumes[0].id == "v1" and not first.done()
                    release.set()
                    assert (await asyncio.wait_for(first, 2)).volumes[0].id == "v1"
                finally:
                    release.set()
                    for query in queries:
                        if not query.done():
                            query.cancel()
                    await asyncio.gather(*queries, return_exceptions=True)
        assert by_query == {"first": [1, 2], "second": [1, 2]} and delays == [1, 1, 2, 2]
        hits = site.counts()
        assert (hits[BOOK], hits[VOLUMES], hits[LOGIN], hits[ACCOUNT], saves) == (8, 2, 1, 1, [True])

    asyncio.run(run())


@pytest.mark.parametrize("cancel_during_sleep", [False, True], ids=["resumes-with-snapshot", "cancel-during-backoff"])
def test_retry_releases_slot_and_freezes_identity_before_first_request(monkeypatch, cancel_during_sleep):
    async def run():
        waiting, release = asyncio.Event(), asyncio.Event()
        pauses = []
        site = MemorySite([(ACCOUNT, "connection")])
        slots = asyncio.Semaphore(1)
        site.slots = slots
        gateway = KmoeGateway(KmoeClient(site, SITE), request_slots=slots)
        cookies = {"fixture": "initial"}

        async def sleep(seconds):
            assert not slots.locked() and not site.in_response
            pauses.append(seconds)
            waiting.set()
            await release.wait()

        monkeypatch.setattr(_gateway, "sleep", sleep)
        operation = asyncio.create_task(gateway.account_for(credential=SimpleNamespace(cookies=cookies)))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            cookies["fixture"] = "changed"
            await asyncio.wait_for(gateway.raw.followed(cookies={"fixture": "other"}), 2)
            if cancel_during_sleep:
                operation.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await operation
            else:
                release.set()
                assert (await asyncio.wait_for(operation, 2)).cookies == {"fixture": "renewed"}
            assert pauses == [1] and not slots.locked()
            hits = [options for _, path, options in site.calls if path == ACCOUNT]
            assert hits == [{"fixture": "initial"}] * (1 if cancel_during_sleep else 2)
        finally:
            if not operation.done():
                operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)

    asyncio.run(run())


def test_cancelled_protocol_request_does_not_back_off_or_attempt_again(install):
    signal = asyncio.CancelledError("fixture cancellation")
    site, delays, saves = install([(LOGIN, signal)])

    async def run():
        async with api.KmdrEngine() as engine:
            with pytest.raises(asyncio.CancelledError):
                await _operation(engine, LOGIN)

    asyncio.run(run())
    assert delays == [] and saves == [] and site.counts()[LOGIN] == 1


@pytest.mark.parametrize("surface", ["same-name", "raw", "independent", "refer", "direct", "search", "mirror"])
def test_retry_is_not_applied_to_other_protocol_surfaces(monkeypatch, surface):
    async def run():
        failures = {"refer": REFER, "search": "/l/term,all,all,sortpoint,all,all,none/1.htm", "mirror": "/login.php"}
        path = failures.get(surface, ACCOUNT)
        site = MemorySite([(path, 503)])
        slots = asyncio.Semaphore(1)
        site.slots = slots
        client = KmoeClient(site, SITE)
        gateway = KmoeGateway(client, request_slots=slots)
        credential = SimpleNamespace(cookies={"fixture": "test"})

        async def forbidden_sleep(seconds):
            pytest.fail("该请求不应进入网关业务重试")

        monkeypatch.setattr(_gateway, "sleep", forbidden_sleep)
        if surface in {"same-name", "raw", "independent"}:
            caller = {"same-name": gateway, "raw": gateway.raw, "independent": client}[surface]
            with pytest.raises(CommunicationError) as failure:
                await caller.account(cookies=credential.cookies)
            assert failure.value.status == 503
        elif surface == "refer":
            confirms = []
            with pytest.raises(api.BusinessError):
                await gateway.refer_source_for("1", "2", credential=credential, on_response=lambda: confirms.append(True))
            assert confirms == []
        elif surface == "direct":
            assert gateway.direct_source_for("1", "2", credential=credential).cookies == credential.cookies
        elif surface == "search":
            with pytest.raises(api.BusinessError) as failure:
                await gateway.search_for("term", credential=credential)
            assert failure.value.code == 51
        else:
            assert await gateway.probe_mirror_checked("https://fallback.invalid") == "https://fallback.invalid"
        assert site.counts()[path] == {"direct": 0, "mirror": 2}.get(surface, 1)

    asyncio.run(run())
