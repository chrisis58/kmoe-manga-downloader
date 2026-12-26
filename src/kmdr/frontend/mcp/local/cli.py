"""独立解析 MCP 命令。帮助和本机令牌管理不依赖服务 SDK。"""

import sys
from argparse import ArgumentParser, ArgumentTypeError, Namespace

_INSTALL = '请使用 Python 3.11 至 3.14 安装服务依赖：pip install "kmoe-manga-downloader[mcp]"'


class _Parser(ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message: str):
        # 拒绝回显误传的令牌、代理地址等参数值。
        super().error("参数无效或缺少必填项，请用 --help 核对当前命令")


def _port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ArgumentTypeError("端口应为 1 至 65535 之间的整数")
    return int(value)


def _nonempty(value: str) -> str:
    if not value.strip():
        raise ArgumentTypeError("设置不能为空")
    return value


def argument_parser() -> ArgumentParser:
    parser = _Parser(prog="kmdr mcp", description="启动个人 MCP 服务或在本机管理访问令牌")
    commands = parser.add_subparsers(title="可用的子命令", dest="command")
    serve = commands.add_parser(
        "serve", help="启动 Streamable HTTP 服务", description="在 /mcp 提供服务，每次请求都需要 Bearer 令牌。", epilog=_INSTALL
    )
    serve.add_argument("--host", type=_nonempty, default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    serve.add_argument("--port", type=_port, default=8000, help="监听端口，默认 8000")
    serve.add_argument("--dest", type=_nonempty, help="下载根目录，默认依次使用已保存目录、启动工作目录")
    serve.add_argument("--allow-host", type=_nonempty, action="append", default=[], help="允许的请求目标主机及端口，可重复指定")
    serve.add_argument("--allow-origin", type=_nonempty, action="append", default=[], help="允许的精确请求来源，可重复指定")
    serve.add_argument("--allow-file-origin", type=_nonempty, action="append", default=[], help="额外允许的 HTTPS 文件来源，可重复指定")
    token = commands.add_parser("token", help="停服后管理访问令牌")
    actions = token.add_subparsers(title="令牌操作", dest="action", required=True)
    actions.add_parser("show", help="在本机交互终端查看令牌")
    actions.add_parser("reset", help="替换令牌，原令牌随即失效")
    return parser


def _serve(args: Namespace) -> int:
    if not (3, 11) <= sys.version_info[:2] < (3, 15):
        print(f"当前 Python 版本不支持 MCP 服务。{_INSTALL}", file=sys.stderr)
        return 2

    from importlib import import_module
    from importlib.metadata import version
    from re import fullmatch

    # 只在启动服务时核实实际安装的发行版；不能假定执行过 extra 安装就一定可用。
    for name, minimum in (("mcp", (2, 4, 1)), ("pydantic", (2, 12, 0)), ("uvicorn", (0, 31, 1))):
        try:
            release = fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.post\d+)?(?:\+[\w.-]+)?", version(name))
            if not release or int(release[1]) != minimum[0] or tuple(map(int, release.groups("0"))) < minimum:
                raise ImportError
            import_module(name)
        except Exception:
            # 损坏的安装也可能在导入时抛出含本机路径或环境信息的异常。
            print(f"MCP 服务依赖 {name} 缺失或版本不兼容。{_INSTALL}", file=sys.stderr)
            return 2

    from kmdr.frontend.mcp.http.server import serve

    return serve(args)


def execute(argv: list[str]) -> int:
    parser = argument_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "token":
        from .token import manage_token

        return manage_token(args.action)

    return _serve(args)
