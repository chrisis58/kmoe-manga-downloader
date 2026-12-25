"""保留原池成员、余额、预留和事务断言，改用本次引擎的账号存储。"""

import asyncio

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.pool import CredentialPool
from tests.callers.fixtures import credential, gateway, profile, store


def test_add_and_check_duplicate():
    async def run():
        accounts, config = store()
        request = api.AddAccountRequest("user_new", "fixture")
        client = gateway(request.username)
        assert (await accounts.add(request, client)).changed
        (member,) = accounts.members()
        assert accounts.snapshot(member).username == request.username
        config.stage_member.assert_called_once_with(0, accounts.snapshot(member))
        config.save.assert_awaited_once()
        assert not accounts.can_add(request)
        assert not (await accounts.add(request, client)).changed
        assert accounts.can_add(api.AddAccountRequest("user_not_exist", "fixture"))
        client.login_checked.assert_awaited_once()

    asyncio.run(run())


def test_remove():
    async def run():
        accounts, config = store()
        assert (await accounts.add(api.AddAccountRequest("user_rem", "fixture"), gateway("user_rem"))).changed
        assert (await accounts.remove("user_rem")).changed
        assert accounts.members() == ()
        config.stage_member.assert_called_with(0, None)
        assert config.save.await_count == 2

    asyncio.run(run())


@pytest.fixture
def pooled():
    accounts, _ = store(credential("pool_user", vip=True))
    pool = CredentialPool(accounts)
    (member,) = pool.members()
    assert pool.available(member) == 590
    return accounts, pool, member


def test_reserve_success(pooled):
    _, pool, member = pooled
    handle = pool.reserve(member, 50)
    assert handle is not None and pool.reserved(member) == 50
    assert pool.available(member) == 540
    handle.rollback()


def test_reserve_fail_insufficient(pooled):
    _, pool, member = pooled
    assert pool.reserve(member, 600) is None
    assert pool.reserved(member) == 0


def test_commit(pooled):
    accounts, pool, member = pooled
    handle = pool.reserve(member, 20)
    handle.commit(is_vip=False)
    assert pool.reserved(member) == 0
    current = accounts.snapshot(member)
    assert current.user_quota.remaining == 70 and current.user_quota.unsynced_usage == 20
    assert current.vip_quota.unsynced_usage == 0


def test_rollback(pooled):
    accounts, pool, member = pooled
    handle = pool.reserve(member, 20)
    handle.rollback()
    assert pool.reserved(member) == 0 and pool.available(member) == 590
    assert accounts.snapshot(member).user_quota.unsynced_usage == 0


def test_update_from_server(pooled):
    async def run():
        accounts, pool, member = pooled
        pool.reserve(member, 50).commit(is_vip=False)
        assert accounts.snapshot(member).user_quota.unsynced_usage == 50
        client = gateway("pool_user")
        client.account_for.return_value = profile("pool_user", total=200, used=59, vip=True)
        assert await accounts.refresh_member(member, client, needed=None, abort_batch=asyncio.Event()) == ()
        quota = accounts.snapshot(member).user_quota
        assert (quota.total, quota.unsynced_usage, quota.used) == (200, 0, 59)

    asyncio.run(run())


def test_transaction_context_manager_commit(pooled):
    async def run():
        accounts, pool, member = pooled
        async with pool.attempt(member, 30, gateway("pool_user"), 1, 1.0) as handle:
            assert handle is not None and pool.reserved(member) == 30
            handle.commit(is_vip=False)
        assert pool.reserved(member) == 0
        assert accounts.snapshot(member).user_quota.unsynced_usage == 30

    asyncio.run(run())
