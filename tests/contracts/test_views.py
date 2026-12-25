import asyncio
import json
from dataclasses import FrozenInstanceError, asdict, dataclass, field, fields, is_dataclass, replace
from enum import Enum
from types import SimpleNamespace

import pytest

from examples.shared_models import sample_details
from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialStatus
from kmdr.engine._accounts.projection import account_view
from kmdr.engine._config.projection import config_view
from kmdr.engine.errors import _failure_info
from kmdr.kmoe.models import BookInfo, VolInfo


def mutable_credential(token):
    """故意提供可写的嵌套对象，验证投影不依赖存储层的不可变性。"""
    return SimpleNamespace(
        username="fixture",
        cookies={"token": token},
        status=CredentialStatus.ACTIVE,
        nickname=None,
        note=None,
        order=1,
        level=2,
        quota_known=True,
        quota_remaining=6,
        vip_quota=None,
        user_quota=SimpleNamespace(reset_day=1, total=8, used=2, remaining=6, unsynced_usage=0, update_at=None),
    )


def public_fields(value):
    if isinstance(value, Enum):
        return value.value
    return {f.name: getattr(value, f.name) for f in fields(value) if not f.metadata.get("sensitive")}


def check_public(value):
    """只允许标量、不可变集合、引用与只读快照；不依靠 repr=False 掩盖秘密。"""
    assert "secret-" not in repr(value)
    if is_dataclass(value):
        assert value.__dataclass_params__.frozen
        for field in fields(value):
            assert field.name not in {"cookies", "password", "headers", "gateway", "context", "reservation", "handle", "session"}
            check_public(getattr(value, field.name))
    elif isinstance(value, tuple):
        for item in value:
            check_public(item)
    else:
        assert value is None or isinstance(value, (Enum, api.AccountRef, str, int, float))


def test_explicit_projections_detach_nested_secrets_and_quota():
    raw = mutable_credential("secret-cookie")
    raw.vip_quota = SimpleNamespace(reset_day=1, total=4, used=1, remaining=3)
    raw.quota_remaining = 9
    raw.note = {"credential": raw, "Authorization": "secret-header"}
    raw.reservation = 12345
    warnings = [api.Notice.REFRESH_FAILED]
    view = account_view(raw, warnings=warnings)
    auth = api.AuthResult(api.AccountRef(), api.Verification.ONLINE, view, [api.Notice.SAVE_FAILED])
    accounts = [view]
    result = api.AccountListResult(accounts, view.available_mb)
    raw.user_quota.unsynced_usage += 5
    raw.user_quota.remaining -= 5
    raw.quota_remaining = 1
    raw.vip_quota = None
    warnings.clear()
    accounts.clear()
    assert result.accounts == (view,) and result.total_available_mb == 9 and result.quota_known
    assert view.user_quota.remaining_mb == 6 and view.vip_quota.remaining_mb == 3
    assert view.warnings == (api.Notice.REFRESH_FAILED,) and view.note is None
    with pytest.raises(FrozenInstanceError):
        view.user_quota.remaining_mb = 100
    raw.quota_known = False
    unknown = account_view(raw)
    assert not unknown.quota_known and unknown.user_quota.remaining_mb is None
    assert not api.AccountListResult((unknown,), None).quota_known
    options = {
        "proxy": "https://user:secret-proxy@site.invalid",
        "callback": "secret-command",
        "headers": {"Cookie": "secret-cookie"},
        "dest": {"Authorization": "secret-header"},
        "retry": 0,
        "credentials": [raw],
    }
    config = config_view("https://user:secret-pw@site.invalid:8080/temp/secret-link?signature=secret-query#secret-fragment", options)
    options["retry"] = 3
    assert config.base_url == "https://site.invalid:8080" and config.retry == 0
    assert config.proxy_display and config.callback_configured and config.dest is None
    check_public((result, unknown, auth, config))


def test_nested_objects_cannot_replace_public_values():
    raw = mutable_credential("secret-cookie")
    with pytest.raises(TypeError, match="QuotaView"):
        replace(account_view(raw), user_quota=raw.user_quota)
    with pytest.raises(TypeError, match="AccountView"):
        api.AccountListResult((raw,), None)
    with pytest.raises(TypeError, match="Notice"):
        account_view(raw, warnings=({"Authorization": "secret-header"},))
    details = sample_details()
    with pytest.raises(TypeError, match="ErrorInfo"):
        api.VolumeResult(details.volumes[0], api.VolumeState.FAILED, error=RuntimeError("secret-error"))
    with pytest.raises(TypeError, match="VolumeTaskSnapshot"):
        api.BatchSnapshot("b", api.BatchState.RUNNING, api.BatchSummary(), tasks=({"reservation": raw},))
    for url in ("https://user:secret-pw@site.invalid/c/1.htm", "https://site.invalid/c/1.htm?key=secret-temp"):
        with pytest.raises(api.BusinessError) as unsafe:
            api.CatalogPage((replace(details.book, url=url),))
        assert unsafe.value.code == 53 and "secret-" not in str(unsafe.value)
    assert api.CatalogPage((details.book,)).books[0] is details.book


def test_request_repr_does_not_log_inputs():
    connection = api.ConnectionOptions("https://user:secret-password@proxy.invalid")
    requests = (
        api.AuthRequest("fixture", "secret-password", connection=connection),
        api.AddAccountRequest("fixture", "secret-password"),
        api.SetOptionsRequest((("proxy", "secret-proxy"),)),
        api.DownloadOptions(callback="secret-command", connection=connection),
        api.ListRequest("https://site.invalid/secret-link"),
        api.SetBaseUrlRequest("https://user:secret-password@site.invalid"),
    )
    assert "secret-" not in repr(requests)
    # 请求不是公开结果；独立调用方仍能按字段元数据过滤日志。
    assert "secret-" not in json.dumps(requests, default=public_fields)


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://u:private-demo@mock.invalid：443", ""),
        ("https://mock.invalid:private-demo", ""),
        ("https://mock.invalid:65536", ""),
        ("https://mock.invalid:", ""),
        ("https://[::1]private-demo", ""),
        ("https://[private-demo", ""),
        ("https://bad..invalid/", ""),
        ("https://bad%40private-demo.invalid/", ""),
        ("https://bad host.invalid/", ""),
        ("https://bad\\private-demo.invalid/", ""),
        ("https://999.0.0.1/", ""),
        ("https://u:private-demo@Mock.Invalid:8443/p?key=private-demo", "https://mock.invalid:8443"),
        ("http://u:private-demo@[2001:db8::1]:8080/p", "http://[2001:db8::1]:8080"),
        ("https://[::1]/private-demo", "https://[::1]"),
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ],
)
def test_config_origin_is_rebuilt_from_validated_parts(url, origin, caplog):
    view = config_view(url, {})
    assert view.base_url == origin
    assert "private-demo" not in repr((view, asdict(view), caplog.text))


@dataclass(frozen=True)
class ExtendedBook(BookInfo):
    headers: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ExtendedVolume(VolInfo):
    headers: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ExtendedQuota(api.QuotaView):
    raw: dict = field(default_factory=dict)


@pytest.mark.parametrize(
    "expose",
    [
        lambda d, raw: api.CatalogPage((ExtendedBook(**vars(d.book), headers=raw),)),
        lambda d, raw: api.BookDetails(d.book, (ExtendedVolume(**vars(d.volumes[0]), headers=raw),)),
        lambda d, raw: api.CatalogPage((replace(d.book, tags=(raw,)),)),
        lambda d, raw: api.BookDetails(d.book, (replace(d.volumes[0], extra_info=raw),)),
        lambda d, raw: api.AccountView("fixture", "active", 1, user_quota=ExtendedQuota(1, raw=raw)),
        lambda d, raw: api.AccountView("fixture", "active", raw),
        lambda d, raw: api.QuotaView(raw),
        lambda d, raw: api.QuotaCheck(0, raw),
        lambda d, raw: api.QuotaCheck(raw, None),
        lambda d, raw: api.AccountListResult((), raw),
        lambda d, raw: api.VolumeResult(d.volumes[0], api.VolumeState.FAILED, error=api.ErrorInfo(51, raw)),
        lambda d, raw: api.DownloadPlanView(d.book, (), ".", "epub", "refer", False, (), (), raw, api.QuotaCheck(0, None)),
        lambda d, raw: api.VolumeTaskSnapshot("t", "b", d.volumes[0], api.VolumeState.RUNNING, "传输", raw),
    ],
)
def test_public_shapes_reject_hidden_mutable_data(expose):
    raw = {"Cookie": "private-demo"}
    with pytest.raises(TypeError) as caught:
        expose(sample_details(), raw)
    raw["Cookie"] = "private-altered"
    assert "private-" not in repr((str(caught.value), caught.value, vars(caught.value)))


def test_transfer_feedback_is_an_immutable_extension_of_the_original_snapshot():
    task = api.VolumeTaskSnapshot("task", "batch", sample_details().volumes[0], api.VolumeState.RUNNING, "downloading", 10, None, None, "卷.epub")
    assert (task.completed_parts, task.retry_count, task.retries_left, task.fell_back, task.notices) == ((), 0, None, False, ())
    parts = [3, 1, 3, 2]
    notices = [api.Notice.ACCOUNT_EXPIRED, api.Notice.QUOTA_REJECTED, api.Notice.ACCOUNT_EXPIRED]
    updated = replace(task, completed_parts=parts, retry_count=2, retries_left=0, fell_back=True, notices=notices)
    parts.clear()
    notices.clear()
    assert updated.completed_parts == (3, 1, 2)
    assert updated.notices == (api.Notice.ACCOUNT_EXPIRED, api.Notice.QUOTA_REJECTED)
    assert updated.retry_count == 2 and updated.retries_left == 0 and updated.fell_back
    with pytest.raises(FrozenInstanceError):
        updated.retry_count = 3
    check_public(updated)


@pytest.mark.parametrize(
    "changes",
    [
        {"completed_parts": [True]},
        {"completed_parts": [0]},
        {"completed_parts": [101]},
        {"completed_parts": [{"secret-part": 1}]},
        {"retry_count": False},
        {"retry_count": -1},
        {"retries_left": "secret-response"},
        {"retries_left": -1},
        {"fell_back": 1},
        {"notices": ["secret-message"]},
        {"notices": [RuntimeError("secret-response")]},
    ],
)
def test_transfer_feedback_rejects_invalid_numbers_and_untrusted_messages(changes):
    with pytest.raises((ValueError, TypeError)) as error:
        api.VolumeTaskSnapshot("t", "b", sample_details().volumes[0], api.VolumeState.RUNNING, "downloading", **changes)
    assert "secret-" not in repr(error.value)


def test_public_quota_and_book_values_stay_detached_after_serialization():
    raw = mutable_credential("private-demo")
    account = account_view(raw)
    tags = ["示例"]
    book = replace(sample_details().book, tags=tags)
    page = api.CatalogPage((book,))
    results = (page, account, api.AccountListResult((account,), 6), api.QuotaCheck(4.0, 6))
    initial = repr(results), json.dumps(results, default=public_fields)
    raw.user_quota.used = 8
    raw.cookies.clear()
    tags.append("private-altered")
    assert initial == (repr(results), json.dumps(results, default=public_fields))
    assert "private-" not in repr(initial) and page.books[0] is book
    for factory in (lambda: api.QuotaCheck(1, raw.user_quota), lambda: api.AccountListResult((), raw.user_quota)):
        with pytest.raises(TypeError):
            factory()


@pytest.mark.parametrize(("available", "known", "insufficient"), [(None, False, False), (0, True, True), (6, True, True), (12, True, False)])
def test_plan_and_check_are_read_only(available, known, insufficient):
    details = sample_details()
    selected = list(details.volumes)
    check = api.QuotaCheck(12, available)
    plan = api.DownloadPlan(api.DownloadPlanView(details.book, selected, "./target", "epub", "refer", False, selected[:1], selected[1:], 4, check))
    selected.clear()
    assert plan.view.selected[0] is details.volumes[0] and plan.view.estimate_mb == 4
    assert check.quota_known is known and check.insufficient is insufficient
    assert api.DownloadPlan(plan.view) != plan
    with pytest.raises(FrozenInstanceError):
        plan.view.check.required_mb = 0
    check_public(plan)


def test_error_mapping_never_copies_exception_text_or_traceback():
    try:
        raise RuntimeError({"headers": {"Proxy-Authorization": "secret-header"}}, "https://cdn.invalid/?key=secret-link")
    except RuntimeError as exc:
        info = _failure_info(exc, fallback=51)
    assert info.code == 51
    assert api.BusinessError(53, diagnostic="secret-response").diagnostic is None
    assert api.BusinessError(53, diagnostic="BOOK_HASH_MISSING").info.diagnostic == "BOOK_HASH_MISSING"
    task = api.VolumeTaskSnapshot("t", "b", sample_details().volumes[0], api.VolumeState.FAILED, "传输", 5)
    failure = api.VolumeResult(task.volume, task.state, task.task_id, info)
    summary = api.BatchSummary(selected=1, failed=1)
    result = api.BatchResult("b", api.BatchState.FAILED, [failure], summary, info)
    snapshot = api.BatchSnapshot("b", result.state, summary, [task], result=result)
    assert snapshot.tasks[0].total_bytes is None and result.first_failure is info
    check_public(snapshot)
    cancelled = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError) as raised:
        _failure_info(cancelled)
    assert raised.value is cancelled


@pytest.mark.parametrize("diagnostic", ["FOLLOW_TEXT_INVALID", "BOOK_TEXT_INVALID"])
def test_decode_diagnostic_must_match_exactly(diagnostic):
    error = api.BusinessError(53, diagnostic=diagnostic)
    assert error.code == 53 and error.diagnostic == error.info.diagnostic == diagnostic
    for unknown in ("OTHER_TEXT_INVALID", diagnostic + ":private-demo", "private-demo/" + diagnostic):
        rejected = api.BusinessError(53, diagnostic=unknown)
        assert rejected.code == 53 and rejected.diagnostic is rejected.info.diagnostic is None
        assert unknown not in repr((rejected, rejected.info, vars(rejected)))


def test_business_codes_and_recovery():
    for code in (10, 11, 12, 13, 21, 22, 23, 31, 41, 42, 43, 44, 45, 50, 51, 52, 53):
        assert _failure_info(api.BusinessError(code)).code == code
    for code, cls in (
        (14, api.ConfigInUseError),
        (24, api.AccountBusyError),
        (46, api.InvalidPlanError),
        (48, api.PathConflictError),
        (49, api.RecordUnavailableError),
    ):
        error = cls()
        assert isinstance(error, api.BusinessError) and error.code == code and error.reason and error.hint
    errors = [api.CapacityError(kind, required=3, available=2) for kind in api.CapacityReason]
    assert {e.kind for e in errors} == {api.CapacityReason.BATCH_TOO_LARGE, api.CapacityReason.TEMPORARILY_FULL}
    assert all((e.code, e.required, e.available) == (47, 3, 2) for e in errors)
    assert len({e.hint for e in errors}) == 2
