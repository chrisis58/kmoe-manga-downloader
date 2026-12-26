"""命令行入口；导入时不加载终端、引擎或用户配置。"""

import sys


def entry_point() -> None:
    if sys.argv[1:2] == ["mcp"]:
        from kmdr.frontend.mcp.local.cli import execute

        code = execute(sys.argv[2:])
    else:
        from kmdr.frontend.terminal.cli import execute

        code = execute()
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    entry_point()
