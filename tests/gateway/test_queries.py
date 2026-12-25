"""隔离验证 5.7 查询切片：真实引擎、账号和配置，按操作注入内存网关。"""

import asyncio
import json
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from aiohttp import ClientSession

from kmdr import engine as api
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._runtime.context import EngineContext
from kmdr.engine._site.gateway import KmoeGateway
from kmdr.engine._site.mirrors import select_gateway, select_site
from kmdr.engine._site.queries import CachedAuthenticator, DefaultAuthenticator, DefaultCataloger, DefaultLister, query_operation
from kmdr.kmoe.client import KmoeClient
from kmdr.kmoe.errors import KmoeError, ResponseParseError, SiteRejected
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

CONFIG_MIRROR = "https://configured.invalid"
OTHER_MIRROR = "https://kxo.moe"
UNTRUSTED_MIRROR = "https://book.invalid"
DEFAULT = "https://kxx.moe"
SAVED_PROXY = "http://fixture:secret-saved@proxy.invalid:8118"
OVERRIDE_PROXY = "http://fixture:secret-override@proxy.invalid:8120"
VOLUME = VolInfo("v1", "无", False, VolumeType.VOLUME, 1, "示例卷", 3, 1.0)
BOOK = BookInfo("b1", "示例书", f"{OTHER_MIRROR}/m/c/b1.htm?from=search#volumes", "作者", "", "")
SECRET = "secret-password secret-cookie secret-token"


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"base_url": f"{CONFIG_MIRROR}:443/", "option": {"proxy": SAVED_PROXY}}), encoding="ascii")
    monkeypatch.setattr(_exclusive, "_config_path", lambda: target)

    async def confirm():
        async with api.KmdrEngine() as engine:
            result = await engine.get(api.DefaultConfigurer).set_base_url(api.SetBaseUrlRequest(f"{CONFIG_MIRROR}:443/"))
            assert result.changed and not result.warnings

    asyncio.run(confirm())
    return target


@pytest.fixture
def only_gateway(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("查询切片禁止前端 HTTP 和绕开网关直接调用协议")

    monkeypatch.setattr(ClientSession, "_request", unexpected)
    for name in ("probe_mirror", "login", "account", "search", "followed", "book_details", "refer_source", "direct_source"):
        monkeypatch.setattr(KmoeClient, name, unexpected)


def test_select_gateway_orders_candidates_and_reuses_selected_connection(config_path, only_gateway, monkeypatch):
    async def run():
        acquired, probes = [], []
        result = DEFAULT

        async def gateway(context, base_url, connection):
            acquired.append((base_url, connection))

            async def probe(*fallbacks):
                probes.append((base_url, fallbacks))
                if result is None:
                    raise api.BusinessError(11)
                return result

            return SimpleNamespace(probe_mirror_checked=probe, base_url=base_url)

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        original = config_path.read_bytes()
        async with api.KmdrEngine() as engine:
            ctx = engine._context
            a = api.ConnectionOptions(proxy=OVERRIDE_PROXY, fake_ua=True)
            assert (await select_site(ctx, a, book_url="//book.invalid:443/c/b1.htm#volumes")).gateway.base_url == DEFAULT
            assert acquired == [(UNTRUSTED_MIRROR, a), (DEFAULT, a)]
            assert probes == [(UNTRUSTED_MIRROR, (CONFIG_MIRROR, DEFAULT, OTHER_MIRROR, "https://koz.moe", "https://mox.moe"))]
            result = UNTRUSTED_MIRROR
            link = f"{UNTRUSTED_MIRROR}/c/b1.htm"
            anonymous = await select_site(ctx, a, book_url=link)
            assert anonymous.origin == anonymous.gateway.base_url == UNTRUSTED_MIRROR and not anonymous.allows_credentials
            with pytest.raises(api.BusinessError) as refused:
                anonymous.credential_gateway()
            assert refused.value.code == 21
            acquired.clear()
            result = f"{CONFIG_MIRROR}:443"
            assert (await select_gateway(ctx, api.ConnectionOptions(), book_url="./c/b1.htm")).base_url == CONFIG_MIRROR
            assert acquired == [(CONFIG_MIRROR, api.ConnectionOptions(proxy=SAVED_PROXY))]
            result = "https://outside.invalid"
            with pytest.raises(api.BusinessError) as invalid:
                await select_gateway(ctx, a)
            assert invalid.value.code == 11 and all(base != result for base, _ in acquired)
            result = None
            with pytest.raises(api.BusinessError) as unavailable:
                await select_gateway(ctx, a)
            assert unavailable.value.code == 11
            acquired.clear()
            with pytest.raises(api.BusinessError) as bad:
                await select_gateway(ctx, a, book_url="https://fixture:secret-user@book.invalid/c/b1.htm")
            assert bad.value.diagnostic == "BOOK_URL_INVALID" and acquired == []
            assert "secret-" not in repr(asdict(bad.value.info))
        assert config_path.read_bytes() == original
        saved = json.loads(original)
        assert saved["base_url"] == f"{CONFIG_MIRROR}:443/" and saved["option"] == {"proxy": SAVED_PROXY}

    asyncio.run(run())


def test_interleaved_anonymous_and_two_accounts_use_own_site_connection_and_snapshot(config_path, only_gateway, monkeypatch):
    async def run():
        acquired, calls = [], []
        profiles = asyncio.Queue()
        release = {name: asyncio.Event() for name in ("a", "b")}
        book_a = BOOK
        book_b = replace(BOOK, url="/c/b1.htm#volumes")
        a_options = api.ConnectionOptions(proxy=OVERRIDE_PROXY, fake_ua=True)
        b_options = api.ConnectionOptions()
        tasks = []

        async def gateway(context, base_url, connection):
            acquired.append((base_url, connection))
            label = (base_url, connection.proxy, connection.fake_ua)

            async def probe(*fallbacks):
                calls.append(("probe", label))
                return base_url

            async def login(username, password):
                calls.append(("login", label, username))
                assert password == "fixture-password"
                if username == "bad":
                    raise api.BusinessError(21)
                return {"token": username}

            async def account(*, credential):
                name = credential.cookies["token"]
                calls.append(("account", label, name))
                profiles.put_nowait(name)
                await release[name].wait()
                return SimpleNamespace(cookies={"token": f"{name}-renewed"}, nickname=name, level=2, ordinary=None, vip=None, is_vip=False)

            async def search(keyword, page, *, credential):
                calls.append(("search", label, keyword, None if credential is None else credential.cookies["token"]))
                return SimpleNamespace(books=(BOOK,) if credential else (), page=page, total_pages=3)

            async def followed(*, credential):
                calls.append(("followed", label, credential.cookies["token"]))
                return (BOOK,)

            async def details(url, *, known_book, credential=None, retry_budget=None):
                calls.append(("detail", label, url, None if credential is None else credential.cookies["token"]))
                if credential is None:
                    raise api.BusinessError(44)
                return SimpleNamespace(book=known_book, volumes=(VOLUME,))

            return SimpleNamespace(
                probe_mirror_checked=probe,
                login_checked=login,
                account_for=account,
                search_for=search,
                followed_for=followed,
                book_details_for=details,
            )

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        original = config_path.read_bytes()
        async with api.KmdrEngine() as engine:
            authenticator = engine.get(DefaultAuthenticator)
            cataloger = engine.get(DefaultCataloger)
            assert engine.get(DefaultAuthenticator) is authenticator

            async def lookup(name, options, book):
                request = api.AuthRequest(name, "fixture-password", auto_save=False, connection=options)
                async with query_operation(engine._context, authenticator, request, book_url=book.url) as operation:
                    query = api.CatalogRequest("示例", 2, options) if name == "a" else api.CatalogRequest(connection=options)
                    catalog, details = await asyncio.gather(operation.catalog(query), operation.details(api.ListRequest(book.url, book, options)))
                    assert await operation.auth() is await operation.auth()
                    assert details.book is book and details.volumes == (VOLUME,) and details.volumes[0] is VOLUME
                    return catalog, details

            try:
                tasks.append(asyncio.create_task(lookup("a", a_options, book_a)))
                assert await asyncio.wait_for(profiles.get(), 2) == "a"
                tasks.append(asyncio.create_task(lookup("b", b_options, book_b)))
                assert await asyncio.wait_for(profiles.get(), 2) == "b"
                with pytest.raises(api.BusinessError) as rejected:
                    await authenticator.authenticate(api.AuthRequest("bad", "fixture-password", auto_save=False, connection=a_options))
                assert rejected.value.code == 21 and all(not pending.done() for pending in tasks)
                anonymous = await cataloger.catalog(api.CatalogRequest("匿名", 3))
                assert (anonymous.books, anonymous.page, anonymous.total_pages) == ((), 3, 3)
                release["b"].set()
                assert (await asyncio.wait_for(tasks[1], 2))[0].books[0] is BOOK
                assert not tasks[0].done()
                release["a"].set()
                a_results = await asyncio.wait_for(tasks[0], 2)
                assert (a_results[0].page, a_results[0].total_pages) == (2, 3)
                assert "secret-" not in repr(tuple(asdict(value) for value in (*a_results, anonymous)))
                assert acquired == [
                    (OTHER_MIRROR, a_options),
                    (CONFIG_MIRROR, api.ConnectionOptions(proxy=SAVED_PROXY)),
                    (CONFIG_MIRROR, a_options),
                    (CONFIG_MIRROR, api.ConnectionOptions(proxy=SAVED_PROXY)),
                ]
                label_a = (OTHER_MIRROR, OVERRIDE_PROXY, True)
                label_b = (CONFIG_MIRROR, SAVED_PROXY, False)
                assert [call for call in calls if call[0] in {"login", "account"}] == [
                    ("login", label_a, "a"),
                    ("account", label_a, "a"),
                    ("login", label_b, "b"),
                    ("account", label_b, "b"),
                    ("login", (CONFIG_MIRROR, OVERRIDE_PROXY, True), "bad"),
                ]
                assert [call for call in calls if call[0] == "detail" and call[-1] is not None] == [
                    ("detail", label_b, book_b.url, "b-renewed"),
                    ("detail", label_a, book_a.url, "a-renewed"),
                ]
                assert ("search", label_b, "匿名", None) in calls and ("search", label_a, "示例", "a-renewed") in calls
                assert ("followed", label_b, "b-renewed") in calls
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        assert config_path.read_bytes() == original

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["one-waiter-cancelled", "shared-failure", "owner-cancelled"])
def test_operation_scoped_auth_is_once_and_joins_on_exit(mode, config_path, only_gateway, monkeypatch):
    async def run():
        logged_in, release, finishing, finish_allowed, cleaned = (asyncio.Event() for _ in range(5))
        waiters = asyncio.Queue()
        requests = []
        tasks = []
        denied = api.BusinessError(21)

        async def login(username, password):
            requests.append("login")
            logged_in.set()
            try:
                await release.wait()
                if mode == "shared-failure":
                    raise denied
                return {"fixture": "issued"}
            finally:
                if mode == "owner-cancelled":
                    finishing.set()
                    await finish_allowed.wait()
                cleaned.set()

        async def account(*, credential):
            requests.append("account")
            return SimpleNamespace(cookies=credential.cookies, nickname="fixture", level=1, ordinary=None, vip=None, is_vip=False)

        async def search(keyword, page, *, credential):
            requests.append("search")
            return SimpleNamespace(books=(), page=page, total_pages=1)

        async def gateway(context, base_url, connection):
            async def probe(*fallbacks):
                return base_url

            return SimpleNamespace(probe_mirror_checked=probe, login_checked=login, account_for=account, search_for=search)

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        async with api.KmdrEngine() as engine:
            authenticator = engine.get(DefaultAuthenticator)

            async def operation():
                async with query_operation(engine._context, authenticator, api.AuthRequest("fixture", "fiction", auto_save=False)) as scope:

                    async def waiting():
                        waiters.put_nowait(None)
                        return await scope.catalog(api.CatalogRequest("同一操作"))

                    try:
                        await logged_in.wait()
                        if mode == "owner-cancelled":
                            await waiting()
                        else:
                            first, second = asyncio.create_task(waiting()), asyncio.create_task(waiting())
                            tasks.extend((first, second))
                            await waiters.get()
                            await waiters.get()
                            if mode == "one-waiter-cancelled":
                                first.cancel()
                                with pytest.raises(asyncio.CancelledError):
                                    await first
                                assert not cleaned.is_set() and not second.done()
                                release.set()
                                assert (await second).books == ()
                            else:
                                release.set()
                                for waiter in (first, second):
                                    with pytest.raises(api.BusinessError) as failed:
                                        await waiter
                                    assert failed.value is denied
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                assert cleaned.is_set()
                with pytest.raises(api.BusinessError):
                    await scope.catalog(api.CatalogRequest("scope 已结束"))

            baseline = asyncio.all_tasks()
            if mode == "owner-cancelled":
                owner = asyncio.create_task(operation())
                try:
                    await asyncio.wait_for(waiters.get(), 2)
                    owner.cancel()
                    await asyncio.wait_for(finishing.wait(), 2)
                    assert not owner.done() and not cleaned.is_set()
                    finish_allowed.set()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(owner, 2)
                    assert cleaned.is_set()
                finally:
                    finish_allowed.set()
                    if not owner.done():
                        owner.cancel()
                        await asyncio.gather(owner, return_exceptions=True)
            else:
                await operation()
            assert asyncio.all_tasks() == baseline
        assert requests == (["login", "account", "search"] if mode == "one-waiter-cancelled" else ["login"])

    asyncio.run(run())


@pytest.mark.parametrize("second", ["parse", "unknown", "unsafe-link", "safe-link"])
def test_lister_leaves_restricted_handler_before_retry_and_projects_public_links(second, config_path, only_gateway, monkeypatch, caplog):
    async def run():
        protocol_calls = []

        class Client:
            def __init__(self, base_url):
                self.base_url = base_url

            async def probe_mirror(self, *fallbacks, **kwargs):
                return self.base_url

            async def login(self, username, password):
                return {"fixture": "secret-cookie"}

            async def account(self, *, cookies):
                return SimpleNamespace(cookies=cookies, nickname="示例", level=1, ordinary=None, vip=None, is_vip=False)

            async def book_details(self, url, *, known_book, cookies):
                protocol_calls.append(cookies)
                if cookies is None:
                    raise SiteRejected("BOOK_RESTRICTED", SECRET)
                if second == "parse":
                    raise ResponseParseError("BOOK_HASH_MISSING", SECRET)
                if second == "unknown":
                    raise KmoeError(SECRET)
                book = replace(known_book, url="/c/b1.htm?token=secret-url") if second == "unsafe-link" else known_book
                return SimpleNamespace(book=book, volumes=(VOLUME,))

        slots = asyncio.Semaphore(1)

        async def gateway(context, base_url, connection):
            return KmoeGateway(Client(base_url), request_slots=slots)

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        async with api.KmdrEngine() as engine:
            authenticator = engine.get(DefaultAuthenticator)
            # 手动调度仅使用引擎的认证和详情 ABC，网络/协议直调已禁止。
            auth = await authenticator.authenticate(api.AuthRequest("fixture", "fiction", auto_save=False))
            request = api.ListRequest(BOOK.url, BOOK)

            async def shared():
                return auth

            lister = engine.get(DefaultLister)
            if second == "safe-link":
                detail = await lister.list(request, shared)
                assert detail.book is BOOK and detail.volumes[0] is VOLUME
            else:
                with pytest.raises(api.BusinessError) as error:
                    await lister.list(request, shared)
                failure = error.value
                assert (failure.code, failure.diagnostic) == {
                    "parse": (53, "BOOK_HASH_MISSING"),
                    "unknown": (51, None),
                    "unsafe-link": (53, "BOOK_URL_INVALID"),
                }[second]
                assert failure.__context__ is failure.__cause__ is None
                assert "secret-" not in repr((asdict(failure.info), vars(failure), caplog.text))
            assert protocol_calls == [None, {"fixture": "secret-cookie"}]

    asyncio.run(run())


def test_cached_auth_only_uses_matching_active_account_without_selecting_or_saving(config_path, only_gateway, monkeypatch):
    async def run():
        calls = []

        async def gateway(context, base_url, connection):
            calls.append(base_url)

            async def probe(*fallbacks):
                return base_url

            async def login(username, password):
                return {"fixture": "secret-cookie"}

            async def account(*, credential):
                return SimpleNamespace(cookies=credential.cookies, nickname="fixture", level=1, ordinary=None, vip=None, is_vip=False)

            return SimpleNamespace(probe_mirror_checked=probe, login_checked=login, account_for=account)

        monkeypatch.setattr(EngineContext, "gateway", gateway)
        async with api.KmdrEngine() as engine:
            cached = engine.get(CachedAuthenticator)
            with pytest.raises(api.BusinessError) as missing:
                await cached.authenticate(api.AuthRequest())
            assert missing.value.code == 21 and not calls
            login = await engine.get(DefaultAuthenticator).authenticate(api.AuthRequest("fixture", "fiction"))
            saved = config_path.read_bytes()
            result = await cached.authenticate(api.AuthRequest(connection=api.ConnectionOptions(proxy=OVERRIDE_PROXY)))
            assert result.verification is api.Verification.CACHED and result.view == login.view
            assert result.account is not login.account and not hasattr(result.account, "cookies")
            assert calls == [CONFIG_MIRROR] and config_path.read_bytes() == saved
            with pytest.raises(api.BusinessError) as explicit:
                await cached.authenticate(api.AuthRequest("fixture", "fiction"))
            assert explicit.value.code == 21 and calls == [CONFIG_MIRROR]

    asyncio.run(run())
