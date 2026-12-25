"""5.6 单进程专项：使用隔离目录和当前平台的真实独占实现，不启动子进程。"""

import asyncio
import json
import os
from contextlib import AsyncExitStack
from pathlib import Path

import pytest

from kmdr import engine as api
from kmdr.engine._runtime import exclusive as _exclusive


async def _busy():
    with pytest.raises(api.ConfigInUseError) as error:
        async with api.KmdrEngine():
            pytest.fail("同一目标不应允许两个持有者")
    assert error.value.code == 14


def test_native_race_at_default_path_across_working_directories(tmp_path, monkeypatch):
    home = Path(os.environ["KMDR_OFFLINE_ROOT"]) / "home"
    assert _exclusive._config_path() == home / ".kmdr"
    original = {p.name for p in home.iterdir() if not p.is_dir()}
    assert ".kmdr.lock" not in original

    async def exercise():
        # 让所有成功进入的引擎留在栈上，所有竞争者返回前不释放。
        async with AsyncExitStack() as stack:
            attempts = await asyncio.gather(*(stack.enter_async_context(api.KmdrEngine()) for _ in range(8)), return_exceptions=True)
            assert sum(isinstance(item, api.KmdrEngine) for item in attempts) == 1
            assert sum(isinstance(item, api.ConfigInUseError) and item.code == 14 for item in attempts) == 7
            monkeypatch.chdir(tmp_path)
            await _busy()
            assert {p.name for p in home.iterdir() if not p.is_dir()} == original
        async with api.KmdrEngine():
            assert {p.name for p in home.iterdir() if not p.is_dir()} == original

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
    assert {p.name for p in home.iterdir() if not p.is_dir()} == original


def test_first_run_relative_aliases_and_independent_targets(isolated_target, monkeypatch):
    first, second = (isolated_target.parent / name for name in ("启动一", "启动二"))
    first.mkdir()
    second.mkdir()
    other = second / ".kmdr"

    async def exercise():
        monkeypatch.chdir(first)
        monkeypatch.setattr(_exclusive, "_config_path", lambda: Path("..") / ".kmdr")
        async with api.KmdrEngine() as owner:
            monkeypatch.chdir(second)
            alias = Path("..") / first.name / ".." / (".KMDR" if os.name == "nt" else ".kmdr")
            monkeypatch.setattr(_exclusive, "_config_path", lambda: alias)
            await _busy()
            assert not isolated_target.exists() and not other.exists()
            with monkeypatch.context() as change:
                change.setattr(_exclusive, "_config_path", lambda: Path(".kmdr"))
                async with api.KmdrEngine() as independent:
                    await _busy()
                    assert not other.exists()
                    result = await independent.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest((("retry", 2),)))
                    assert result.changed and not result.warnings
                    assert not isolated_target.exists()
            # 首个引擎在原目录进入，切目录后保存仍应落在最初锁定的目标。
            result = await owner.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest((("retry", 3),)))
            assert result.changed and not result.warnings
            assert json.loads(isolated_target.read_bytes())["option"]["retry"] == 3
            assert json.loads(other.read_bytes())["option"]["retry"] == 2
            assert not (first / ".kmdr").exists()
            await _busy()
        async with api.KmdrEngine() as restarted:
            assert (await restarted.get(api.DefaultConfigurer).read()).retry == 3

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="仅检查本机 Win32 文件名规则")
@pytest.mark.parametrize("suffix", [".", " ", ""], ids=["dot", "space", "extended"])
@pytest.mark.parametrize("alias_first", [False, True], ids=["normal-first", "alias-first"])
def test_windows_alias_before_first_file_creation(isolated_target, monkeypatch, suffix, alias_first):
    # 用相邻的真实文件确认当前卷的 Win32 规则，不把该规则套给其他平台。
    def alias(path):
        return path.with_name(path.name + suffix) if suffix else Path("\\\\?\\" + str(path))

    probe = isolated_target.with_name("probe.json")
    probe.write_bytes(b"{}")
    assert probe.samefile(alias(probe))
    first, second = (alias(isolated_target), isolated_target) if alias_first else (isolated_target, alias(isolated_target))

    async def exercise():
        monkeypatch.setattr(_exclusive, "_config_path", lambda: first)
        async with api.KmdrEngine() as owner:
            monkeypatch.setattr(_exclusive, "_config_path", lambda: second)
            await _busy()
            assert not isolated_target.exists()
            if suffix:
                assert owner._context.target.path == isolated_target
                result = await owner.get(api.DefaultConfigurer).set_options(api.SetOptionsRequest((("retry", 5),)))
                assert result.changed and not result.warnings
                assert first.samefile(second)
                assert json.loads(isolated_target.read_bytes())["option"]["retry"] == 5
                await _busy()

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="仅检查本机 Win32 扩展路径")
@pytest.mark.parametrize("suffix", [".", " "], ids=["dot", "space"])
@pytest.mark.parametrize("strip_parent_prefix", [False, True], ids=["native", "legacy-resolve"])
def test_extended_literal_filename_is_not_trimmed(isolated_target, monkeypatch, suffix, strip_parent_prefix):
    literal = Path("\\\\?\\" + str(isolated_target) + suffix)
    isolated_target.write_bytes(b"{}")
    assert isolated_target.samefile(isolated_target.with_name(".kmdr" + suffix)) and not literal.exists()
    if strip_parent_prefix:
        resolve = Path.resolve

        def legacy_resolve(path, **kwargs):
            resolved = resolve(path, **kwargs)
            return Path(str(resolved).removeprefix("\\\\?\\")) if path == literal.parent else resolved

        monkeypatch.setattr(Path, "resolve", legacy_resolve)

    async def exercise():
        async with api.KmdrEngine():
            monkeypatch.setattr(_exclusive, "_config_path", lambda: literal)
            async with api.KmdrEngine() as independent:
                target = independent._context.target
                assert target.path.name == ".kmdr" + suffix
                assert target.path.drive.startswith("\\\\?\\")
                assert _exclusive._key(target.path) != _exclusive._key(isolated_target)
                await _busy()
        assert isolated_target.read_bytes() == b"{}" and not literal.exists()

    asyncio.run(exercise())


def test_invalid_target_and_change_before_first_read_fail_closed(isolated_target):
    async def exercise():
        async with api.KmdrEngine() as owner:
            assert not isolated_target.exists()
            isolated_target.mkdir()
            with pytest.raises(api.BusinessError) as read_error:
                await owner.get(api.DefaultConfigurer).read()
            assert read_error.value.code == 11
        with pytest.raises(api.BusinessError) as invalid:
            async with api.KmdrEngine():
                pytest.fail("不是普通文件的配置不能取得独占权")
        assert invalid.value.code == 11 and not any(isolated_target.iterdir())

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="仅检查本机 CreateMutexW 创建失败")
def test_native_mutex_creation_failure_is_not_contention(isolated_target, monkeypatch):
    lock = _exclusive._windows_lock

    async def exercise():
        with monkeypatch.context() as change:
            # 只对当前临时目标的键附加非法分隔符。仍调用真实 Win32 API，不操作 ACL。
            change.setattr(_exclusive, "_windows_lock", lambda key: lock(key + "\\invalid"))
            with pytest.raises(api.BusinessError) as error:
                async with api.KmdrEngine():
                    pytest.fail("无效的命名互斥对象不能视为取得锁")
            assert error.value.code == 11 and not isinstance(error.value, api.ConfigInUseError)
        async with api.KmdrEngine():
            await _busy()
        assert not isolated_target.exists()

    asyncio.run(exercise())


@pytest.mark.parametrize("fault", [PermissionError, OSError], ids=["permission", "initialization"])
def test_injected_lock_failure_is_not_contention(isolated_target, monkeypatch, fault):
    def fail(*args):
        raise fault("fixture-private-path")

    async def exercise():
        with monkeypatch.context() as change:
            change.setattr(_exclusive, "_windows_lock" if os.name == "nt" else "_unix_lock", fail)
            with pytest.raises(api.BusinessError) as error:
                async with api.KmdrEngine():
                    pytest.fail("锁初始化失败时不能继续进入")
            assert error.value.code == 11 and not isinstance(error.value, api.ConfigInUseError)
            assert error.value.__context__ is error.value.__cause__ is None
            assert "fixture-private-path" not in repr(error.value)
        async with api.KmdrEngine():
            await _busy()
        assert not isolated_target.exists()

    asyncio.run(exercise())


def test_real_symlink_write_and_retarget_do_not_redirect_save(isolated_target, monkeypatch):
    directory = isolated_target.parent
    original, different = directory / "original.json", directory / "different.json"
    original.write_bytes(b'{"option":{"retry":1}}')
    different.write_bytes(b'{"option":{"retry":4}}')
    monkeypatch.chdir(directory)
    try:
        isolated_target.symlink_to(original.name)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("WinError 1314：当前环境无创建符号链接的权限，未调整系统设置")
        raise

    async def exercise():
        async with api.KmdrEngine() as owner:
            manager = owner.get(api.DefaultConfigurer)
            assert (await manager.read()).retry == 1
            with monkeypatch.context() as change:
                change.setattr(_exclusive, "_config_path", lambda: original)
                await _busy()
                result = await manager.set_options(api.SetOptionsRequest((("retry", 2),)))
                assert result.changed and not result.warnings
                assert isolated_target.is_symlink() and isolated_target.samefile(original)
                assert json.loads(original.read_bytes())["option"]["retry"] == 2
                await _busy()
            saved, untouched = original.read_bytes(), different.read_bytes()
            replacement = directory / "new-link"
            replacement.symlink_to(different.name)
            assert replacement.is_symlink() and replacement.resolve(strict=True) == different
            assert isolated_target.is_symlink() and isolated_target.resolve(strict=True) == original
            replacement.replace(isolated_target)
            with pytest.raises(api.BusinessError) as changed:
                owner._context.target.check()
            assert changed.value.code == 11
            result = await manager.set_options(api.SetOptionsRequest((("retry", 3),)))
            assert result.warnings == (api.Notice.SAVE_FAILED,)
        assert isolated_target.is_symlink() and isolated_target.samefile(different)
        assert original.read_bytes() == saved and different.read_bytes() == untouched
        async with api.KmdrEngine() as reopened:
            assert (await reopened.get(api.DefaultConfigurer).read()).retry == 4

    asyncio.run(exercise())
