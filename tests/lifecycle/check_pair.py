"""仅由可信离线外层在隔离完成后调用。无命令行入口，不启动其他进程。"""

import os
import sys
from pathlib import Path
from unittest.mock import patch


async def run_role(role, shared_target, private_target, receive, report, *, crash=False):
    """同一对解释器交换持有者，第二轮复用第一轮已经保存的共享配置。"""
    if role not in ("a", "b") or shared_target.anchor or not private_target.is_absolute():
        raise ValueError("离线角色或目标类型无效")
    if Path.cwd() != Path(os.environ["KMDR_TEST_DIR"]) or Path.home() != Path(os.environ["HOME"]):
        raise RuntimeError("离线工作目录或主目录不匹配")
    shared = shared_target.resolve()
    if not private_target.resolve().is_relative_to(Path.home().resolve()) or shared == private_target.resolve():
        raise ValueError("独立目标必须位于本角色的主目录且不能与共享目标重合")

    from kmdr import engine as api
    from kmdr.engine._runtime import exclusive as _exclusive
    from tests.offline_pair import CRASH_EXIT

    # 竞争期间只查元数据，不能为核对内容自行打开共享文件。外层守卫保持生效。
    accesses = []
    watching = False

    def audit(event, args):
        if watching and event in ("open", "os.remove", "os.rename"):
            for path in args[: 2 if event == "os.rename" else 1]:
                if isinstance(path, (str, bytes, os.PathLike)) and Path(os.fsdecode(path)).resolve() == shared:
                    accesses.append(event)

    sys.addaudithook(audit)

    def snapshot():
        try:
            info = shared_target.stat()
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    async def expect(action):
        if await receive() != action:
            raise RuntimeError("离线角色指令次序无效")

    async def save_and_reopen(target, value):
        with patch.object(_exclusive, "_config_path", return_value=target):
            async with api.KmdrEngine() as engine:
                config = engine.get(api.DefaultConfigurer)
                if target == shared_target and role == "a":
                    # 第二轮在原独占释放后才读取，核对第一次写入未被竞争者改动。
                    assert (await config.read()).retry == 22
                result = await config.set_options(api.SetOptionsRequest((("retry", value),)))
                assert result.changed and not result.warnings
            async with api.KmdrEngine() as restarted:
                assert (await restarted.get(api.DefaultConfigurer).read()).retry == value

    async def hold():
        await expect("hold")
        with patch.object(_exclusive, "_config_path", return_value=shared_target):
            async with api.KmdrEngine():
                report("held")
                if crash:
                    await expect("crash")
                    # 不执行 __aexit__、finally 或解释器清理，独占权只能由系统回收。
                    os._exit(CRASH_EXIT)
                await expect("release")
        report("released")

    async def contend():
        nonlocal watching
        await expect("busy")
        before = snapshot()
        assert (before is None) == (role == "b")
        watching = True
        try:
            with patch.object(_exclusive, "_config_path", return_value=shared_target):
                try:
                    async with api.KmdrEngine():
                        raise AssertionError("共享目标出现双持有")
                except api.ConfigInUseError as error:
                    assert type(error) is api.ConfigInUseError and error.code == 14
            assert not accesses and snapshot() == before
            report("busy")
            await expect("private")
            await save_and_reopen(private_target, 11 if role == "a" else 12)
            assert not accesses and snapshot() == before
        finally:
            watching = False
        report("private-ok")
        await expect("reopen")
        await save_and_reopen(shared_target, 21 if role == "a" else 22)
        report("reopened")

    if role == "a":
        await hold()
        await contend()
    else:
        await contend()
        if not crash:
            await hold()
    await expect("stop")
    report("stopped")
