"""在真实临时文件完成、原子替换尚未开始的位置交错取消、保存和退出。"""

import asyncio
import json
import os
import threading
from dataclasses import replace

import pytest

from kmdr import engine as api
from kmdr.engine._accounts.credentials import CredentialSnapshot
from kmdr.engine._config import store as _config


class _BlockedReplace:
    def __init__(self, monkeypatch, target, fail):
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.snapshots = []
        self.finished = threading.Event()
        self.target = target
        self.fail = fail
        self.replace = _config.os.replace
        monkeypatch.setattr(_config.os, "replace", self)

    def __call__(self, temporary, target):
        assert target == self.target and temporary.parent == target.parent
        self.snapshots.append(json.loads(temporary.read_bytes()))
        if len(self.snapshots) == 1:
            self.loop.call_soon_threadsafe(self.started.set)
            try:
                assert self.release.wait(timeout=5)
                if self.fail:
                    raise PermissionError("fixture-private")
                self.replace(temporary, target)
            finally:
                self.finished.set()
        else:
            assert self.finished.is_set(), "前次替换尚未结束"
            self.replace(temporary, target)


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("cancel_waiter", [False, True])
def test_cancelled_save_serializes_latest_accounts_and_close(isolated_target, monkeypatch, fail, cancel_waiter):
    async def exercise():
        before = asyncio.all_tasks()
        scope = await api.KmdrEngine().__aenter__()
        config = await scope._context.config()
        original = isolated_target.read_bytes()
        gate = _BlockedReplace(monkeypatch, isolated_target, fail)
        old = CredentialSnapshot({"token": "fixture-old"}, "a", note="第一笔")
        current = replace(old, cookies={"token": "fixture-new"}, note="同账号更新")
        other = CredentialSnapshot({"token": "fixture-other"}, "b", note="不同账号")
        config.stage_member(0, old)
        config.stage_login(old)
        first = asyncio.create_task(config.save())
        try:
            await gate.started.wait()
            first.cancel()
            config.stage_member(0, current)
            queued = asyncio.create_task(config.save())
            await asyncio.sleep(0)
            # 在第二次保存已等待写锁之后才变更；若在锁外生成快照，第二笔就会缺失这些字段。
            config.stage_login(current)
            config.stage_member(1, other)
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done() and not queued.done()
            if cancel_waiter:
                queued.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await queued
            closing = asyncio.create_task(scope.__aexit__(None, None, None))
            await asyncio.sleep(0)
            closing.cancel()
            with pytest.raises(api.ConfigInUseError):
                async with api.KmdrEngine():
                    pytest.fail("底层写入结束前不应释放配置独占权")
            assert not closing.done() and not first.done() and len(gate.snapshots) == 1
            assert isolated_target.read_bytes() == original
        finally:
            gate.release.set()
            await scope.__aexit__(None, None, None)
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(asyncio.CancelledError):
            await closing
        if not cancel_waiter:
            assert not await queued
        first_record, latest = gate.snapshots
        assert first_record["cookie"] == old.cookies and [row["note"] for row in first_record["cred_pool"]] == [old.note]
        assert latest == json.loads(isolated_target.read_bytes()) and latest["cookie"] == current.cookies
        assert [row["note"] for row in latest["cred_pool"]] == [current.note, other.note]
        expected = {isolated_target}
        if os.name != "nt":
            # Unix 必须保留同一私有锁目录及锁 inode；它不是未清理的配置临时文件。
            directory = isolated_target.parent / f".kmdr-locks-{os.geteuid()}"
            assert directory.is_dir() and not directory.is_symlink()
            (lock,) = directory.iterdir()
            assert lock.is_file() and not lock.is_symlink() and lock.stat().st_size == 0
            expected.add(directory)
        assert set(isolated_target.parent.iterdir()) == expected
        async with api.KmdrEngine() as restarted:
            fresh = await restarted._context.config()
            assert fresh.login.cookies == current.cookies and fresh.members == (current, other)
            assert not await fresh.save()
        assert len(gate.snapshots) == 2 and asyncio.all_tasks() == before

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))


@pytest.mark.parametrize("fail", [False, True])
def test_cancelled_save_acknowledges_actual_result_before_unlock(isolated_target, monkeypatch, fail):
    async def exercise():
        async with api.KmdrEngine() as engine:
            config = await engine._context.config()
            original = isolated_target.read_bytes()
            gate = _BlockedReplace(monkeypatch, isolated_target, fail)
            config.stage_login(CredentialSnapshot({"token": "fixture-login"}))
            writing = asyncio.create_task(config.save())
            try:
                await gate.started.wait()
                writing.cancel()
                await asyncio.sleep(0)
                assert not writing.done()
            finally:
                gate.release.set()
            with pytest.raises(asyncio.CancelledError):
                await writing
            assert gate.finished.is_set() and (isolated_target.read_bytes() == original) is fail
        # 关闭仅补写实际失败的脏快照，已替换成功的不重写。
        assert len(gate.snapshots) == (2 if fail else 1)
        assert json.loads(isolated_target.read_bytes()) == gate.snapshots[0]

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
