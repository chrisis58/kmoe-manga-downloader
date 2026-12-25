"""命令行入口；导入时不加载终端、引擎或用户配置。"""


def entry_point() -> None:
    from kmdr.frontend.terminal.cli import execute

    code = execute()
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    entry_point()
