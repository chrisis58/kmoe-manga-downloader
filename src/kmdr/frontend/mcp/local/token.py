"""生成、展示并在停服后管理本机服务令牌，不依赖 MCP SDK。"""

import asyncio
import secrets
import sys

from kmdr.engine import BusinessError, KmdrEngine, ServiceCredentials, ServiceToken


def _generate() -> ServiceToken:
    return ServiceToken(secrets.token_urlsafe(32))


def _show(token: ServiceToken) -> bool:
    # 检查和写入同一个流；不能在标准输出重定向时改用其他通道展示。
    stream = sys.stdout
    try:
        if not (sys.stdin.isatty() and stream.isatty()):
            return False
        print(f"MCP 访问令牌：{token.value}", file=stream, flush=True)
    except (AttributeError, OSError, ValueError):
        return False
    return True


async def acquire_token(engine: KmdrEngine) -> ServiceToken:
    """在服务已有的独占作用域内取得令牌；只展示已经保存的新值。"""
    credentials = engine.get(ServiceCredentials)
    current = await credentials.read()
    if current is not None:
        return current
    token, created = await credentials.initialize(_generate())
    if created and not _show(token):
        print("已保存 MCP 访问令牌。请停服后在本机交互终端运行 kmdr mcp token show 查看。", file=sys.stderr)
    return token


async def _manage(action: str) -> int:
    async with KmdrEngine() as engine:
        credentials = engine.get(ServiceCredentials)
        if action == "show":
            token = await credentials.read()
            if token is None:
                print("尚未设置 MCP 访问令牌。首次启动服务时会生成令牌。", file=sys.stderr)
                return 42
            if not _show(token):
                print("仅可在本机交互终端查看令牌，请勿重定向输入或输出。", file=sys.stderr)
                return 43
            return 0
        if action != "reset":
            raise BusinessError(41)
        await credentials.replace(_generate())
    print("MCP 访问令牌已重置。请在本机运行 kmdr mcp token show，并更新所有可信客户端的凭证。")
    return 0


def manage_token(action: str) -> int:
    try:
        return asyncio.run(_manage(action))
    except BusinessError as error:
        if error.code == 14:
            print("[14] 配置已被占用，请先停服或结束使用同一配置的命令后重试。", file=sys.stderr)
        else:
            hint = error.hint or "请检查配置及其所在目录的私有权限后重试。"
            print(f"[{error.code}] 令牌操作失败：{error.reason}。{hint}", file=sys.stderr)
        return error.code
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("令牌操作已取消。", file=sys.stderr)
        return 130
    except Exception:
        print("[50] 令牌操作失败，请在本机核对配置后重试。", file=sys.stderr)
        return 50
