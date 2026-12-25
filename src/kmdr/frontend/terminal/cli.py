"""终端进程边界：语法错误由 argparse 处理，业务错误保留数字码。"""

import asyncio
import codecs
import sys

from rich.console import Console

from kmdr import __version__

from .arguments import argument_parser


def _console() -> Console:
    # 重定向中沿用 1.x 的 UTF-8 日志，不修改调用方流的编码或关闭其缓冲区。
    stream = sys.stdout
    try:
        isatty = getattr(stream, "isatty", None)
        redirected = not (callable(isatty) and isatty())
    except (OSError, ValueError):
        redirected = True
    if redirected and getattr(stream, "buffer", None) is not None:
        stream.flush()
        stream = codecs.getwriter("utf-8")(stream.buffer, errors="backslashreplace")
    # FORCE_COLOR 不能把输出管道变成可交互终端。
    return Console(file=stream, log_path=False, force_terminal=False if redirected else None)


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

    console = _console()
    terminal = Terminal(console, args.mode == "interactive")
    log = not terminal.rich
    if log:
        terminal.show(f"[Lifecycle:Start] 启动 kmdr，版本 {__version__}")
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
    finally:
        if log:
            terminal.show("[Lifecycle:End] 运行结束，kmdr 已退出")
