"""终端进程边界：语法错误由 argparse 处理，业务错误保留数字码。"""

import asyncio

from rich.console import Console

from kmdr import __version__

from .arguments import argument_parser


def execute(argv=None) -> int:
    parser = argument_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "version":
        print(__version__)
        return 0

    from kmdr.engine import BusinessError, CapacityError

    from .commands import run
    from .output import Terminal, error_text

    console = Console(log_path=False)
    terminal = Terminal(console, args.mode == "interactive")
    try:
        return asyncio.run(run(args, console=console))
    except BusinessError as error:
        if isinstance(error, CapacityError):
            terminal.show(f"{error.kind.value}：所需 {error.required}，可用 {error.available}")
        terminal.show(error_text(error.info))
        return error.code
    except (KeyboardInterrupt, asyncio.CancelledError):
        terminal.show("操作已取消")
        return 130
    except Exception:
        # 不将第三方异常、请求参数、堆栈或连接信息写到终端，详细模式也一样。
        terminal.show(error_text(BusinessError(50).info))
        return 50
