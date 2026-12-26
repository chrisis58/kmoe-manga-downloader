"""从本地 wheel 缓存构建并在一次性 venv 验证；测试本身始终由 tests.offline 启动。"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def verify(stage: Path, cache: Path, *, builder=sys.executable, mcp: bool = False) -> None:
    if stage.is_relative_to(ROOT):
        raise ValueError("产物验证临时目录必须位于仓库外")
    if mcp and not (3, 11) <= sys.version_info[:2] < (3, 15):
        raise ValueError("MCP 产物验证需要 Python 3.11 至 3.14")
    links = stage / "links"
    links.mkdir()
    for wheel in cache.rglob("*.whl"):
        if wheel.is_file() and not wheel.name.lower().startswith("kmoe_manga_downloader-"):
            target = links / wheel.name
            if not target.exists():
                shutil.copyfile(wheel, target)

    def run(*args, cwd=stage):
        subprocess.run(args, check=True, cwd=cwd)

    pip = ("-m", "pip", "--disable-pip-version-check", "--no-cache-dir")
    offline = ("--no-index", "--find-links", str(links), "--only-binary=:all:")
    run(builder, *pip, "wheel", *offline, "--no-deps", "--wheel-dir", stage, ROOT)
    (artifact,) = stage.glob("kmoe_manga_downloader-*.whl")
    run(sys.executable, "-m", "venv", stage / "venv")
    python = stage / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # 让安装器从本次构建的元数据解析 extra；单独安装 SDK 会掩盖依赖声明缺失。
    requirement = f"kmoe-manga-downloader[mcp] @ {artifact.as_uri()}" if mcp else artifact
    run(python, *pip, "install", *offline, requirement, "pytest")
    run(python, *pip, "check")

    check = stage / "check"
    for name in ("tests", "examples"):
        shutil.copytree(ROOT / name, check / name, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"))
    shutil.copyfile(ROOT / "pyproject.toml", check / "pyproject.toml")
    suite = (python, "-B", "-m", "tests.offline", "-o", "pythonpath=", "-p", "tests.packaging.installed", "-q", "--tb=short")
    run(*suite, "tests/kmoe/check_isolation.py", cwd=check)
    run(*suite, "tests/lifecycle/check_mcp_entry.py", cwd=check)
    run(*suite, "tests/integration/check_headless.py", cwd=check)
    regression = ("tests/packaging/check_wheel.py", "tests/integration", "tests/scheduling", "tests/accounts/test_roundtrip.py")
    if mcp:
        run(*suite, "--mcp", "tests/mcp/check_cold_service.py", cwd=check)
        run(*suite, "--mcp", *regression, "tests/mcp/clients", cwd=check)
    else:
        run(*suite, *regression, cwd=check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="已备好的本地依赖 wheel 目录，含构建工具和 pytest")
    parser.add_argument("--builder", default=sys.executable, help="用于构建通用 wheel 的 Python 绝对路径；安装与测试始终使用当前版本")
    parser.add_argument("--mcp", action="store_true", help="验证 mcp 可选安装及真实回环客户端，仅适用 Python 3.11 至 3.14")
    args = parser.parse_args()
    for key in tuple(os.environ):
        if key.upper().startswith(("KMOE_", "KMDR_", "PIP_", "PYTEST_", "POETRY_")) or key.upper() in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            del os.environ[key]
    os.environ.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1", PYTHONNOUSERSITE="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    with tempfile.TemporaryDirectory(prefix="kmdr-wheel-") as directory:
        verify(Path(directory).resolve(), args.cache.resolve(strict=True), builder=args.builder, mcp=args.mcp)
