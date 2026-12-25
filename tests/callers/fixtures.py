"""虚构账号和内存存储，仅替换 I/O，使用引擎自身的账号与额度逻辑。"""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from kmdr.engine._accounts.credentials import CredentialSnapshot, CredentialStatus, Quota
from kmdr.engine._accounts.store import AccountStore
from kmdr.engine._config.store import _record
from kmdr.engine._runtime import exclusive as _exclusive
from kmdr.engine._site import gateway as _gateway
from kmdr.engine._site.connection import Connection
from kmdr.kmoe._account import AccountProfile, RemoteAllowance


def credential(username="user", *, order=1, status=CredentialStatus.ACTIVE, vip=False, known=True, total=100, used=10):
    now = time.time()
    return CredentialSnapshot(
        {"test-token": username},
        username,
        level=1,
        order=order,
        status=status,
        quota_known=known,
        user_quota=Quota(1, total, used, update_at=now),
        vip_quota=Quota(1, 500, 0, update_at=now) if vip else None,
    )


def profile(username, *, total=100, used=10, vip=False):
    return AccountProfile(
        "昵称",
        1,
        vip,
        RemoteAllowance(1, total, used) if total is not None else None,
        RemoteAllowance(1, 500, 0) if vip else None,
        {"test-token": username},
    )


def store(*members, login=None):
    config = Mock(members=members, login=login, save=AsyncMock(return_value=()))
    return AccountStore(config), config


def gateway(username):
    return SimpleNamespace(
        login_checked=AsyncMock(return_value={"test-token": username}),
        account_for=AsyncMock(return_value=profile(username)),
    )


def install_site(monkeypatch, tmp_path, *members):
    """首个成员同时是默认身份。直接构造虚构响应，不建立任何网络连接。"""
    path = tmp_path / "fixture.json"
    data = {"cred_pool": [_record(member) for member in members]}
    if members:
        data.update(username=members[0].username, cookie=dict(members[0].cookies))
    path.write_text(json.dumps(data), encoding="ascii")
    monkeypatch.setattr(_exclusive, "_config_path", lambda: path)
    monkeypatch.setattr(_gateway, "sleep", AsyncMock())
    client = SimpleNamespace(
        login=AsyncMock(side_effect=lambda name, password: {"test-token": name}),
        account=AsyncMock(side_effect=lambda *, cookies: profile(cookies["test-token"])),
        probe_mirror=AsyncMock(return_value="https://kxx.moe"),
    )

    async def connect(cls, base_url, options, request_slots, *, before_credentials):
        assert base_url == "https://kxx.moe"
        return cls(SimpleNamespace(close=AsyncMock()), _gateway.KmoeGateway(client, request_slots=request_slots))

    monkeypatch.setattr(Connection, "open", classmethod(connect))
    return client
