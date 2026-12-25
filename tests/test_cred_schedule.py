"""候选排序的兼容性：只观察下一轮的成员、优先级和轮转，不绑定缓存布局。"""

import asyncio

from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialStatus
from kmdr.engine._accounts.pool import CredentialPool
from tests.callers.fixtures import credential, gateway, store


def candidates(accounts, pool, preferred=None):
    return [accounts.snapshot(ref).username for ref in pool.candidates(preferred)]


def test_scheduling_basic_round_robin():
    accounts, _ = store(credential("user1"), credential("user2"), credential("user3"))
    pool = CredentialPool(accounts)
    assert candidates(accounts, pool) == ["user1", "user2", "user3"]
    assert candidates(accounts, pool) == ["user2", "user3", "user1"]
    assert candidates(accounts, pool) == ["user3", "user1", "user2"]


def test_scheduling_tiered_priority():
    accounts, _ = store(credential("normal"), credential("vip1", order=0), credential("vip2", order=0))
    pool = CredentialPool(accounts)
    assert candidates(accounts, pool) == ["vip1", "vip2", "normal"]
    assert candidates(accounts, pool) == ["vip2", "vip1", "normal"]


def test_scheduling_sticky_session():
    accounts, _ = store(credential("user1"), credential("user2"))
    pool = CredentialPool(accounts)
    assert candidates(accounts, pool, pool.members()[1]) == ["user2", "user1"]


def test_scheduling_sticky_invalid():
    accounts, _ = store(credential("user1"), credential("user2", status=CredentialStatus.INVALID))
    pool = CredentialPool(accounts)
    assert candidates(accounts, pool, pool.members()[1]) == ["user1"]


def test_scheduling_status_filtering():
    accounts, _ = store(
        credential("active"), credential("invalid", status=CredentialStatus.INVALID), credential("disabled", status=CredentialStatus.DISABLED)
    )
    assert candidates(accounts, CredentialPool(accounts)) == ["active"]


def test_pool_cache_behavior():
    """外部配置副本不直接加入池；重载存储后才可见。"""
    accounts, config = store(credential("user1"))
    pool = CredentialPool(accounts)
    assert candidates(accounts, pool) == ["user1"]
    config.members += (credential("user2"),)
    assert candidates(accounts, pool) == ["user1"]
    reloaded = type(accounts)(config)
    assert candidates(reloaded, CredentialPool(reloaded)) == ["user1", "user2"]


def test_add_removes_cache():
    """从管理接口修改成员或顺序，不需手工清理缓存，也不沿用旧轮转位置。"""

    async def run():
        accounts, _ = store(credential("user1"))
        pool = CredentialPool(accounts)
        assert candidates(accounts, pool) == ["user1"]
        assert (await accounts.add(api.AddAccountRequest("user2", "fixture", order=1), gateway("user2"))).changed
        assert candidates(accounts, pool) == ["user1", "user2"]
        assert (await accounts.update(api.UpdateAccountRequest("user2", order=0))).changed
        assert candidates(accounts, pool) == ["user2", "user1"]
        assert (await accounts.remove("user1")).changed
        assert candidates(accounts, pool) == ["user2"]

    asyncio.run(run())
