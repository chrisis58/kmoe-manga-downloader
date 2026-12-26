"""使用真实目录和作用域；仅替换单卷网络执行。"""

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kmdr import engine as api
from kmdr.engine._downloads import planning
from kmdr.engine._scheduling import tasks
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType


def _stored(tmp_path, dest):
    # scenario 已在此写入虚构账号；保留它，显式控制是否有目录选项。
    path = tmp_path / ".kmdr"
    data = json.loads(path.read_bytes())
    data["option"] = {} if dest is None else {"dest": dest}
    path.write_text(json.dumps(data), encoding="ascii")


async def _plan(scope, ids="ab", *, dest=None, names=None):
    book = BookInfo("book", "测试书", "/c/book.htm", "匿名", "", "")
    volumes = tuple(VolInfo(key, "", False, VolumeType.VOLUME, i + 1, names[i] if names else key, 2, 8) for i, key in enumerate(ids))
    return await scope.first.plan(scope.account, api.BookDetails(book, volumes), api.VolumeSelection(), api.DownloadOptions(dest=dest, format="epub"))


def _redirect(folder, outside):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(folder))
    else:
        folder.symlink_to(outside, target_is_directory=True)


def _forbid_unchecked_scans(monkeypatch):
    # 只监视被测模块，离线沙箱本身仍需使用 realpath 来审核文件操作。
    path = Mock(wraps=os.path)
    path.exists.side_effect = path.realpath.side_effect = lambda *args: pytest.fail("不能通过普通路径接口探测受限目标")
    for module in (planning, tasks):
        monkeypatch.setattr(module, "os", SimpleNamespace(path=path))


@pytest.mark.parametrize("source", ["explicit", "config", "cwd"])
def test_fixed_root_priority_and_recheck_existing(scenario, tmp_path, monkeypatch, source):
    start = tmp_path / "start"
    start.mkdir()
    (start / "explicit").mkdir()
    (start / "config").mkdir()
    expected = start if source == "cwd" else start / source
    _stored(tmp_path, None if source == "cwd" else "config")
    policy = api.AccessPolicy(start_dir=str(start), dest="explicit" if source == "explicit" else None)
    monkeypatch.chdir(tmp_path)

    async def check():
        async with scenario(access_policy=policy) as scope:
            access = scope.engine.get(api.RestrictedAccess)
            with pytest.raises(api.BusinessError) as uninitialized:
                await _plan(scope)
            assert uninitialized.value.code == 11
            startup = await access.initialize()
            assert (Path(startup.path), startup.source) == (expected, source)
            monkeypatch.chdir(start / "config")
            await scope.engine.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest((("dest", str(tmp_path)),)))
            assert await access.initialize() == startup
            for requested in (str(expected), str(tmp_path), "", "../elsewhere"):
                with pytest.raises(api.BusinessError) as denied:
                    await _plan(scope, dest=requested)
                assert (denied.value.code, denied.value.diagnostic) == (41, "dest")
            folder = expected / "测试书"
            folder.mkdir()
            (folder / scope.target("a").name).write_bytes(b"first")
            plan = await _plan(scope)
            assert Path(plan.view.target_path) == folder
            assert [v.id for v in plan.view.skipped] == ["a"]
            assert [v.id for v in plan.view.pending] == ["b"]
            (folder / scope.target("b").name).write_bytes(b"late")
            receipt = await scope.first.submit(plan)
            assert receipt.summary == api.BatchSummary(selected=2, skipped=2)
            assert all(item.skip_reason is api.SkipReason.EXISTS for item in receipt.skipped)
            assert not scope.calls

    _forbid_unchecked_scans(monkeypatch)
    asyncio.run(check())


@pytest.mark.parametrize(("dest", "stored"), [("missing", "."), ("file", "."), (None, "missing"), (None, "file"), (None, " ")])
def test_invalid_selected_root_never_falls_back(scenario, tmp_path, dest, stored):
    _stored(tmp_path, stored)
    (tmp_path / "file").touch()

    async def check():
        async with scenario(access_policy=api.AccessPolicy(start_dir=str(tmp_path), dest=dest)) as scope:
            with pytest.raises(api.BusinessError) as denied:
                await scope.engine.get(api.RestrictedAccess).initialize()
            assert (denied.value.code, denied.value.diagnostic) == (41, "dest")
            with pytest.raises(api.BusinessError) as uninitialized:
                await _plan(scope)
            assert uninitialized.value.code == 11 and not scope.calls

    asyncio.run(check())


@pytest.mark.parametrize("replacement", ["directory", "second_file"])
def test_outside_link_rejects_plan_and_entire_admission(scenario, tmp_path, monkeypatch, replacement):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()

    async def check():
        async with scenario(access_policy=api.AccessPolicy(start_dir=str(tmp_path), dest="root")) as scope:
            await scope.engine.get(api.RestrictedAccess).initialize()
            manager = scope.engine._context.downloads()
            folder = root / "测试书"
            folder.mkdir()
            plan = await _plan(scope)
            sentinel = outside / scope.target("b").name
            sentinel.write_bytes(b"outside")
            if replacement == "directory":
                folder.rename(root / "original")
                _redirect(folder, outside)
            else:
                os.link(sentinel, folder / sentinel.name)
            for operation in (lambda: _plan(scope), lambda: scope.first.submit(plan)):
                with pytest.raises(api.BusinessError) as denied:
                    await operation()
                assert (denied.value.code, denied.value.diagnostic, denied.value.__context__) == (41, "dest", None)
                assert not manager._records and not manager._targets and not manager._preparing
                assert manager._pool is None and not scope.calls
            assert sentinel.read_bytes() == b"outside"

    _forbid_unchecked_scans(monkeypatch)
    asyncio.run(check())


def test_link_created_after_acceptance_fails_instead_of_skipping(scenario, tmp_path, monkeypatch):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()

    async def check():
        started, release = asyncio.Event(), asyncio.Event()

        async def hold_first(task, context):
            assert task.volume.id == "a"
            started.set()
            await release.wait()

        async with scenario(hold_first, access_policy=api.AccessPolicy(start_dir=str(root), dest=".")) as scope:
            await scope.engine.get(api.RestrictedAccess).initialize()
            first = await scope.first.submit(await _plan(scope, "a"))
            await started.wait()
            queued = await scope.first.submit(await _plan(scope, "b"))
            duplicate = await scope.second.submit(await _plan(scope, "b"))
            assert duplicate.skipped[0].original_batch_id == queued.batch_id
            with pytest.raises(api.PathConflictError):
                await scope.first.submit(await _plan(scope, "c", names="b"))
            sentinel = outside / scope.target("b").name
            sentinel.write_bytes(b"outside")
            _redirect(root / "测试书", outside)
            release.set()
            assert (await scope.first.wait(first.batch_id)).summary.completed == 1
            result = await scope.first.wait(queued.batch_id)
            assert result.summary.failed == 1 and result.summary.skipped == 0
            assert (result.first_failure.code, result.first_failure.diagnostic) == (51, "FILE_IO_FAILED")
            assert len(scope.calls) == 1 and sentinel.read_bytes() == b"outside"
            assert not scope.engine._context.downloads()._targets

    _forbid_unchecked_scans(monkeypatch)
    asyncio.run(asyncio.wait_for(check(), timeout=10))
