"""1.3：预估仅计算缺失项；实际预检先看全部选择，执行才跳过。"""

import asyncio
import json
from collections import Counter
from unittest.mock import AsyncMock, Mock

import pytest

from tests.offline_support import SITE, MockSite


@pytest.mark.parametrize(
    ("case", "expected_quota", "checks_balance"),
    [
        ("single-known", 6, True),
        ("single-zero", 0, True),
        ("single-unknown", None, False),
        ("pool-known", 15, False),
        ("pool-unknown", None, False),
    ],
)
def test_preview_and_real_skip(download_sample, restored_config, monkeypatch, tmp_path, case, expected_quota, checks_balance):
    from kmdr.core import context
    from kmdr.core.pool import CredentialPool
    from kmdr.core.structure import CredentialStatus
    from kmdr.module.authenticator import utils as auth_utils
    from kmdr.module.downloader import base, misc
    from kmdr.module.downloader.FailoverDownloader import FailoverDownloader
    from kmdr.module.downloader.ReferViaDownloader import ReferViaDownloader

    s = download_sample
    selected = [s.volume(1, 8), s.volume(2, 4)]
    target = tmp_path / "样本书"
    target.mkdir()
    old = target / "[Kmoe][样本书][卷1].epub"
    new = target / "[Kmoe][样本书][卷2].epub"
    old.write_bytes(b"existing-fixture")
    book_source = f"{SITE}/fixture.epub"
    site = MockSite(
        {
            s.source(selected[1]): s.response(text=json.dumps({"code": 200, "url": book_source})),
            book_source: s.response(b"new-fixture"),
        }
    )
    pool = case.startswith("pool")
    primary = s.cred(0 if case in {"single-zero", "single-unknown"} else (9 if pool else 6), known=case != "single-unknown")
    config = restored_config.config
    if pool:
        extra = s.cred(6, "fixture-alt", known=case != "pool-unknown", note="虚构备注", order=2)
        extra.user_quota.update_at = 0 if case == "pool-unknown" else extra.user_quota.update_at
        disabled = s.cred(100, "fixture-disabled", status=CredentialStatus.DISABLED)
        config.cred_pool = [primary, extra, disabled]
        monkeypatch.setattr(context, "_lazy_cred_pool", CredentialPool(restored_config))
    refresh = AsyncMock(return_value=s.cred(6, "fixture-alt", known=False, note="虚构备注", order=2))
    monkeypatch.setattr(auth_utils, "check_status", refresh)
    save = Mock(wraps=restored_config.update)
    monkeypatch.setattr(restored_config, "update", save)
    emit, progress, warn = Mock(), Mock(), Mock()
    confirm = Mock(return_value=False)
    monkeypatch.setattr(base, "emit", emit)
    monkeypatch.setattr(base, "log", warn)
    monkeypatch.setattr(misc, "emit_progress", progress)
    monkeypatch.setattr(base.Confirm, "ask", confirm)
    monkeypatch.setattr(base, "is_interactive", lambda: True)

    async def exercise():
        kind = FailoverDownloader if pool else ReferViaDownloader
        options = dict(dest=str(tmp_path), retry=0, **({"method": 1} if pool else {}))
        preview = kind(explain=True, **options)
        preview._session = site
        await preview.download(primary, s.book, selected)
        result = emit.call_args.kwargs
        assert result["estimate_quota_usage_mb"] == 4
        assert result["avai_quota_mb"] == expected_quota
        assert result["skipped"] == [{"name": "卷1", "size": 8}]
        assert result["to_download"] == [{"name": "卷2", "size": 4}]
        assert not site.requests and not new.exists()
        assert not progress.called and not confirm.called
        assert save.call_count == int(pool)
        assert primary.user_quota.unsynced_usage == 0
        if case == "pool-unknown":
            refresh.assert_awaited_once()
            assert refresh.await_args.kwargs["username"] == "fixture-alt"
            assert not extra.quota_known
        else:
            refresh.assert_not_awaited()

        download = kind(**options)
        download._session = site
        if checks_balance:
            await download.download(primary, s.book, selected)
            confirm.assert_called_once()
            assert confirm.call_args.kwargs["default"] is False
            assert "12.00 MB" in confirm.call_args.args[0]  # 8 已有 + 4 缺失。
            assert not site.requests and not new.exists()
            monkeypatch.setattr(base, "is_interactive", lambda: False)
        await download.download(primary, s.book, selected)
        assert old.read_bytes() == b"existing-fixture"
        assert new.read_bytes() == b"new-fixture"
        assert [request[0] for request in site.requests] == [s.source(selected[1]), book_source]
        assert Counter((event.kwargs["status"], event.kwargs["volume"]) for event in progress.call_args_list) == Counter(
            [
                ("skipped", "卷1"),
                ("downloading", "卷2"),
                ("completed", "卷2"),
            ]
        )
        assert emit.call_args.kwargs == dict(book=s.book.name, total=2, completed=1, failed=0, skipped=1)
        if checks_balance:
            assert "12.00 MB" in warn.call_args.args[0]
        else:
            confirm.assert_not_called()
            warn.assert_not_called()
        if pool:
            assert save.call_count == 2
            # 已有卷的预留可与另一卷交错；断言实际结算总量，不依赖哪个账号先拿到名额。
            assert primary.user_quota.unsynced_usage + extra.user_quota.unsynced_usage == 4
            assert all(context._lazy_cred_pool.get_pooled(member, 1).reserved == 0 for member in (primary, extra))

    asyncio.run(exercise())


def test_single_account_quota_combines_regular_vip_and_local_usage(download_sample):
    from kmdr.core.structure import QuotaInfo
    from kmdr.module.downloader.ReferViaDownloader import ReferViaDownloader

    async def exercise():
        credit = download_sample.cred(10, vip_quota=QuotaInfo(1, 20, 2, unsynced_usage=3))
        credit.user_quota.used = 6
        credit.user_quota.unsynced_usage = 2
        downloader = ReferViaDownloader()
        assert downloader._avai_quota(credit) == 17
        credit.quota_known = False
        assert downloader._avai_quota(credit) is None

    asyncio.run(exercise())
