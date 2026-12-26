"""单进程 Streamable HTTP。SDK 会话无状态，业务引擎与配置独占覆盖整个服务期。"""

import asyncio
import os
import socket
import sys
from argparse import Namespace
from contextlib import closing

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from kmdr.engine import AccessPolicy, BusinessError, DefaultConfigurer, KmdrEngine, RestrictedAccess

from ..local.token import acquire_token
from . import safety
from .security import HttpPolicy

# 仅供 MCP 匿名下载，不能作为镜像或接收站点凭证。
_FILE_ORIGINS = ("https://dlkm.kmoe8.com",)


async def _reject(send, status):
    headers = [(b"www-authenticate", b"Bearer")] if status == 401 else []
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


def _application(engine, startup):
    from ..protocol.server import ToolServer
    from ..tools.registry import builtins

    sdk = ToolServer(engine, startup, builtins())
    safety.disable_telemetry(sdk)
    # 不让 SDK 再用默认回环名单拒绝已验证的 HTTPS 反代。唯一入口在读取正文前
    # 检查原始重复头、精确来源与令牌，不信任转发头，仍由 SDK 校验 Content-Type。
    return sdk.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=safety.MAX_BODY,
        transport_security=TransportSecuritySettings(validate_host=False, validate_origin=False),
    )


class ServiceApp:
    def __init__(self, args: Namespace):
        self._http = HttpPolicy(args)
        self._access = AccessPolicy(os.getcwd(), args.dest, (*_FILE_ORIGINS, *args.allow_file_origin))
        self._host = args.host
        self._port = args.port
        self._ready = None
        self._stopping = asyncio.Event()
        self.failure = None

    def stop_accepting(self):
        self._stopping.set()
        self._ready = None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._lifespan(scope, receive, send)
        ready = self._ready
        if ready is None:
            return await _reject(send, 503)
        app, token = ready
        status = self._http.authorize(scope, token)
        if status != 200:
            return await _reject(send, status)
        if scope["path"] != "/mcp":
            return await _reject(send, 404)
        headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]
        await self._dispatch(app, {**scope, "headers": headers}, receive, send)

    async def _dispatch(self, app, scope, receive, send):
        # SDK 的 JSON 断连选项仅适用于现代协议。两代统一由本层监听，
        # 只撤销本次 HTTP 调用，已交给引擎的下载不属于该请求。
        complete = asyncio.Event()
        disconnected = asyncio.Event()

        async def read():
            if complete.is_set():
                await disconnected.wait()
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body"):
                complete.set()
            return message

        async def watch():
            await complete.wait()
            while (await receive())["type"] != "http.disconnect":
                pass
            disconnected.set()

        async def checked(scope, receive, send):
            if self._stopping.is_set() or disconnected.is_set():
                return await _reject(send, 503)
            await app(scope, receive, send)

        request = asyncio.create_task(safety.dispatch(checked, scope, read, send))
        tasks = (request, asyncio.create_task(watch()), asyncio.create_task(self._stopping.wait()))
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if not request.cancelled():
            request.result()
        elif not disconnected.is_set():
            await _reject(send, 503)

    async def _lifespan(self, scope, receive, send):
        # 让 SDK 直接消费 lifespan；只在 SDK 就绪后发布入口，关闭应答延迟到引擎退出。
        started = False
        finished = False

        async def incoming():
            message = await receive()
            if message["type"] == "lifespan.shutdown":
                self.stop_accepting()
            return message

        async def outgoing(message):
            nonlocal started, finished
            if message["type"] == "lifespan.startup.complete":
                if self._stopping.is_set():
                    raise BusinessError(11)
                source = {"explicit": "启动参数", "config": "CLI 配置", "cwd": "注意：未配置目录，将使用启动工作目录"}[startup.source]
                host = f"[{self._host}]" if ":" in self._host else self._host
                print(f"MCP 监听 http://{host}:{self._port}/mcp；下载根目录（{source}）：{startup.path}", file=sys.stderr)
                if config.callback_configured:
                    print("已配置的下载回调在 MCP 服务中禁用。", file=sys.stderr)
                self._ready = (app, token)
                started = True
                await send(message)
            elif message["type"] == "lifespan.shutdown.complete":
                finished = True
            # SDK 失败报文可能带 traceback；仅由外层发送固定错误。

        try:
            async with KmdrEngine(access_policy=self._access) as engine:
                startup = await engine.get(RestrictedAccess).initialize()
                config = await engine.get(DefaultConfigurer).read()
                app = _application(engine, startup)
                token = await acquire_token(engine)
                try:
                    await app(scope, incoming, outgoing)
                finally:
                    self._ready = None
        except BusinessError as error:
            self.failure = (error.code, error.hint or error.reason)
        except Exception:
            self.failure = (11, "请检查服务设置和可选依赖。")
        if not finished or self.failure:
            self.failure = self.failure or (11, "服务未能正常启动或关闭。")
            phase = "shutdown" if started else "startup"
            await send({"type": f"lifespan.{phase}.failed", "message": "MCP 服务初始化或关闭失败"})
        else:
            await send({"type": "lifespan.shutdown.complete"})


class _Server(uvicorn.Server):
    _closing = False

    async def startup(self, sockets=None):
        try:
            await super().startup(sockets=sockets)
        except Exception:
            # 传入预绑定 socket 时，事件循环仍可能在创建监听器时失败。
            if self.config.app._ready is not None:
                await self.lifespan.shutdown()
            raise

    async def shutdown(self, sockets=None):
        self._closing = True
        self.config.app.stop_accepting()
        await super().shutdown(sockets=sockets)

    def handle_exit(self, sig, frame):
        # 再次收到停止信号也不跳过 lifespan 收尾和配置独占释放。
        self.config.app.stop_accepting()
        self.should_exit = True

    async def serve(self, sockets=None):
        async def run():
            try:
                await super(_Server, self).serve(sockets=sockets)
            except SystemExit:
                # uvicorn 在 lifespan 启动失败时使用 SystemExit，不让它中断宿主事件循环。
                if not self.config.app.failure:
                    self.config.app.failure = (11, "服务未能启动，请检查监听设置。")
            finally:
                # 部分支持的 uvicorn 版本在启动期间收到停止信号时直接返回。
                if self.started and not self._closing:
                    await self.shutdown(sockets=sockets)

        task = asyncio.create_task(run())
        cancelled = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                self.config.app.stop_accepting()
                self.should_exit = True
                cancelled = exc
        task.result()
        if cancelled is not None:
            raise cancelled


def make_server(app: ServiceApp) -> uvicorn.Server:
    return _Server(
        uvicorn.Config(
            app, interface="asgi3", lifespan="on", ws="none", access_log=False, proxy_headers=False, log_config=None, workers=1, server_header=False
        )
    )


def serve(args: Namespace) -> int:
    try:
        with safety.quiet_logs():
            app = ServiceApp(args)
            # 先独占绑定端口但不监听；只有成功进入 lifespan 后 uvicorn 才接收连接。
            family, kind, proto, _, address = socket.getaddrinfo(args.host, args.port, type=socket.SOCK_STREAM)[0]
            with closing(socket.socket(family, kind, proto)) as listener:
                if os.name == "nt":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind(address)
                asyncio.run(make_server(app).serve(sockets=[listener]))
            if not app.failure:
                return 0
            code, hint = app.failure
    except BusinessError as error:
        code, hint = error.code, error.hint or error.reason
    except OSError:
        code, hint = 11, "请检查监听地址、端口占用与本机目录权限。"
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except Exception:
        code, hint = 50, "请检查服务运行条件。"
    print(f"[{code}] MCP 服务失败：{hint}", file=sys.stderr)
    return code
