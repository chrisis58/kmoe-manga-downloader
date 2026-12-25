"""9.3：调用方仅通过公开组件管理配置、账号和预览，终端不重算余额。"""

import asyncio
from dataclasses import FrozenInstanceError
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console

from examples.shared_models import sample_details
from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialStatus
from kmdr.engine._config import store as _config
from kmdr.engine._runtime.context import EngineContext
from kmdr.frontend.terminal.arguments import argument_parser
from kmdr.frontend.terminal.commands import run
from kmdr.kmoe.errors import CommunicationError
from tests.callers.fixtures import credential, install_site, profile
from tests.callers.scope import public_scope
from tests.contracts.test_views import check_public


@pytest.fixture
def no_scheduler(monkeypatch):
    scheduler = Mock(side_effect=AssertionError("查询和规划不应启动下载调度"))
    monkeypatch.setattr(EngineContext, "downloads", scheduler)
    yield
    scheduler.assert_not_called()


def test_manage_settings_and_accounts_before_preview(monkeypatch, tmp_path, no_scheduler):
    site = install_site(monkeypatch, tmp_path)

    async def exercise():
        async with api.KmdrEngine() as engine:
            config: api.Configurer = engine.get(api.DefaultConfigurer)
            manager: api.AccountManager = engine.get(api.DefaultAccountManager)
            initial = await config.read()
            assert initial.retry is initial.format is None
            assert (await config.set_options(api.SetOptionsRequest((("format", "mobi"), ("retry", 0))))).changed
            saved = await config.read()
            assert (saved.format, saved.retry) == ("mobi", 0)
            assert (await config.unset(api.UnsetRequest("retry"))).changed
            assert (await config.read()).retry is None
            assert initial.format is None and saved.retry == 0
            with pytest.raises(FrozenInstanceError):
                saved.retry = 1

            for username in ("first", "second"):
                added = await manager.add(api.AddAccountRequest(username, "secret-fixture", order=2, note="原备注"))
                assert added.changed and not added.warnings
            request = api.AccountListRequest()
            before = await manager.list(request)
            assert before.total_available_mb == 180 and len(before.accounts) == 2
            assert (await manager.use(api.AccountRequest("first"))).changed
            first = await manager.status(api.StatusRequest())
            assert first.username == "first" and first.available_mb == 90
            assert (await manager.update(api.UpdateAccountRequest("second", order=1, note="新备注"))).changed
            assert (await manager.use(api.AccountRequest("second"))).changed
            second = await manager.status(api.StatusRequest())
            after = await manager.list(request)
            assert second.username == "second" and second.user_quota.remaining_mb == 90
            assert (after.accounts[1].order, after.accounts[1].note) == (1, "新备注")
            assert (before.accounts[1].order, before.accounts[1].note) == (2, "原备注")
            assert site.login.await_count == 2 and site.account.await_count == 4

            auth = await engine.get(api.CachedAuthenticator).authenticate(api.AuthRequest())
            options = api.DownloadOptions(dest=str(tmp_path))
            details = sample_details()
            selected = api.VolumeSelection(ids={details.volumes[0].id})
            plan = await engine.get(api.FailoverReferViaDownloader).plan(auth.account, details, selected, options)
            assert plan.view.format == "mobi" and plan.view.check == api.QuotaCheck(4, 180)
            assert site.account.await_count == 4
            with pytest.raises(FrozenInstanceError):
                plan.view.check.available_mb = 0
            with pytest.raises(FrozenInstanceError):
                second.user_quota.remaining_mb = 0
            assert (await manager.remove(api.AccountRequest("first"))).changed
            remaining = await manager.list(request)
            assert remaining.total_available_mb == 90 and remaining.accounts == (after.accounts[1],)
            assert first.username == "first" and before.total_available_mb == plan.view.check.available_mb == 180
            check_public((initial, saved, first, second, before, after, remaining, auth, plan))
            assert (await config.clear(api.ClearRequest("option"))).changed
            assert (await config.read()).format is None and plan.view.format == "mobi"

    asyncio.run(exercise())


@pytest.mark.parametrize("unknown", [False, True])
def test_active_totals_and_independent_refresh_and_save_warnings(monkeypatch, tmp_path, no_scheduler, unknown):
    site = install_site(
        monkeypatch,
        tmp_path,
        credential("unavailable", total=35),
        credential("verified"),
        credential("disabled", status=CredentialStatus.DISABLED, total=900),
    )

    def lookup(*, cookies):
        username = cookies["test-token"]
        if username == "unavailable":
            raise CommunicationError("secret-upstream")
        if username == "disabled":
            return profile(username, total=10, used=10)
        return profile(username, total=None if unknown else 60)

    site.account.side_effect = lookup
    monkeypatch.setattr(_config, "_write", Mock(side_effect=OSError("secret-path")))

    async def exercise():
        async with api.KmdrEngine() as engine:
            manager = engine.get(api.DefaultAccountManager)
            before = await manager.list(api.AccountListRequest())
            assert before.total_available_mb == 115 and not before.warnings
            assert before.accounts[2].status == "disabled" and before.accounts[2].available_mb == 890
            refreshed = await manager.refresh(api.AccountListRequest())
            failed, verified, exhausted = refreshed.accounts
            assert failed.warnings == (api.Notice.REFRESH_FAILED,) and failed.available_mb == 25
            assert not verified.warnings and verified.available_mb == (None if unknown else 50)
            assert refreshed.warnings == (api.Notice.SAVE_FAILED,)
            assert exhausted.status == "quota_exceeded" and not exhausted.warnings
            assert refreshed.total_available_mb == (None if unknown else 75)
            assert refreshed.quota_known is not unknown and before.total_available_mb == 115
            check_public((before, refreshed))

    asyncio.run(exercise())


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize(("total", "expected"), [(None, "未知"), (17.25, "17.25 MB")])
def test_cli_displays_supplied_pool_result_without_recomputing(refresh, total, expected):
    # 故意使合计无法由单行数值推算，避免终端擅自汇总或用零替代未知值。
    failed = api.AccountView("first", "active", 11, warnings=(api.Notice.REFRESH_FAILED,))
    success = api.AccountView("second", "active", 20, note="示例")
    listing = api.AccountListResult((failed, success), total, (api.Notice.SAVE_FAILED,))
    query = AsyncMock(return_value=listing)
    manager = SimpleNamespace(refresh=query) if refresh else SimpleNamespace(list=query)
    calls = []
    scope = public_scope({api.DefaultAccountManager: manager}, calls)
    args = argument_parser().parse_args(["pool", "list", "--num-workers", "2", *(["--refresh"] if refresh else [])])
    output = StringIO()
    assert asyncio.run(run(args, console=Console(file=output, width=160), engine_factory=lambda: scope)) == 0
    assert calls == [api.DefaultAccountManager]
    query.assert_awaited_once_with(api.AccountListRequest(num_workers=2))
    text = output.getvalue()
    assert f"活跃账号可用额度合计：{expected}" in text
    assert text.index("first") < text.index(api.Notice.REFRESH_FAILED.value) < text.index("second")
    assert "示例" in text and api.Notice.SAVE_FAILED.value in text
