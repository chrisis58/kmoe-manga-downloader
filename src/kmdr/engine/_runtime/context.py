"""仅供引擎和组件使用的依赖作用域，不作为前端服务定位器公开。"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Hashable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional, TypeVar
from weakref import WeakKeyDictionary

from ..errors import BusinessError
from ..requests import ConnectionOptions, DownloadOptions
from .exclusive import ConfigTarget

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from .._accounts.pool import CredentialPool
    from .._accounts.store import AccountStore
    from .._config.store import ConfigStore
    from .._downloads.planning import PlanBinding
    from .._scheduling.tasks import DownloadTaskManager
    from .._site.connection import Connection
    from .._site.gateway import KmoeGateway
    from .._transfer.root import RestrictedRoot
    from ..access import AccessPolicy, AccessSummary
    from ..views import DownloadPlan

_Resource = TypeVar("_Resource")


class Component:
    """可重入的组件基类。仅注入稳定依赖；直接构造的无依赖替身仍可省略上下文。"""

    def __init__(self, context: Optional["EngineContext"] = None):
        self._context = context


_T = TypeVar("_T", bound=Component)


def component(cls: type[_T]) -> type[_T]:
    """声明具体类可由引擎构造。标记不向子类传递，不注册全局实例。"""
    if not isinstance(cls, type) or not issubclass(cls, Component):
        raise TypeError("引擎组件必须继承 Component")
    cls.__kmdr_component__ = cls
    return cls


def _accepts_context(cls: type[Component]) -> bool:
    """只检查实际入口的函数签名，避免对组件类本身做相等性检查。"""
    call = type(cls).__call__
    if call is not type.__call__:
        hooks = [call]  # 自定义元类决定如何转交参数。
    else:
        # type.__call__ 将同一组参数传给有效的 __new__ 和 __init__（含继承）。
        hooks = []
        if cls.__new__ is not object.__new__:
            hooks.append(cls.__new__)
        if cls.__init__ is not object.__init__:
            hooks.append(cls.__init__)
    for hook in hooks:
        signature = inspect.signature(hook)
        try:
            signature.bind(None, None)  # 用占位值模拟接收者和一个位置参数。
        except TypeError:
            return False
    return bool(hooks)


@dataclass(frozen=True)
class DownloadParameters:
    """规划前的数值快照；队列与历史未显式指定时留给后续调度层确定默认值。"""

    num_workers: int
    retry: int
    queue_size: Optional[int]
    history_limit: Optional[int]


def _checked_number(key: str, value: int) -> int:
    if type(value) is not int or value < (0 if key == "retry" else 1):
        raise BusinessError(41, diagnostic=key)
    return value


class EngineContext:
    def __init__(
        self,
        target: ConfigTarget,
        *,
        num_workers: Optional[int] = None,
        queue_size: Optional[int] = None,
        history_limit: Optional[int] = None,
        access_policy: Optional["AccessPolicy"] = None,
    ):
        from ..access import AccessPolicy

        if access_policy is not None and type(access_policy) is not AccessPolicy:
            raise BusinessError(41)
        self.access_policy = access_policy
        self._access_lock = asyncio.Lock()
        self._root = None
        self._summary = None
        for key, value in (("num_workers", num_workers), ("queue_size", queue_size), ("history_limit", history_limit)):
            if value is not None:
                _checked_number(key, value)
        self._num_workers = num_workers
        self._queue_size = queue_size
        self._history_limit = history_limit
        self.target = target
        self._loop = asyncio.get_running_loop()
        self._running = True
        # 元类可自定义相等性甚至禁用哈希。构造期间持有类，发布后由实例持有具体类。
        self._components: dict[int, Component] = {}
        self._building: dict[int, type[Component]] = {}
        self._ready = {}
        self._pending: dict[Hashable, asyncio.Task] = {}
        self._cleanup = AsyncExitStack()
        self._request_slots: Optional[asyncio.Semaphore] = None
        self.plans: WeakKeyDictionary[DownloadPlan, PlanBinding] = WeakKeyDictionary()
        self._downloads: Optional[DownloadTaskManager] = None

    def _check_running(self):
        if self._running:
            try:
                if asyncio.get_running_loop() is self._loop:
                    return
            except RuntimeError:
                pass
        raise BusinessError(11)

    def get(self, cls: type[_T]) -> _T:
        self._check_running()
        key = id(cls)
        if (
            not isinstance(cls, type)
            or not issubclass(cls, Component)
            or vars(cls).get("__kmdr_component__") is not cls
            or inspect.isabstract(cls)
            or inspect.iscoroutinefunction(cls.__init__)
            or inspect.iscoroutinefunction(cls.__new__)
            or key in self._building
        ):
            raise BusinessError(11)
        cached = self._components.get(key)
        if type(cached) is cls:
            return cached
        self._building[key] = cls
        try:
            # 构造内部的 TypeError 直接传播，不换参重试。
            instance = cls(self) if _accepts_context(cls) else cls()
            if type(instance) is not cls:
                raise BusinessError(11)
            self._check_running()
            self._components[key] = instance
            return instance
        finally:
            del self._building[key]

    async def config(self) -> "ConfigStore":
        async def open_config():
            from .._config.store import ConfigStore

            return await ConfigStore.open(self.target)

        return await self._resource("config", open_config)

    async def initialize_access(self) -> "AccessSummary":
        from ..access import AccessSummary, _open_root

        async with self._access_lock:
            self._check_running()
            policy = self.access_policy
            if policy is None:
                raise BusinessError(11)
            if self._summary is None:
                config = await self.config()
                stored = config.download_directory() if policy.dest is None else None
                # 就绪前验证生效的数值、代理和格式；不读取回调内容，不创建消费者。
                options = DownloadOptions(dest=policy.dest or stored or policy.start_dir, callback="")
                parameters = await self.download_parameters(options)
                config.effective_download(options, retry=parameters.retry)
                # 可写性探针会创建并删除临时文件。调用方取消后仍由作用域持有线程任务，
                # 下次初始化共用在途检查，退出必须等到清理完成才放开配置独占。
                probe = self._pending.get("root")
                if probe is None:
                    probe = asyncio.create_task(asyncio.to_thread(_open_root, policy, stored))
                    self._pending["root"] = probe
                    probe.add_done_callback(lambda done: self._finished("root", done))
                root, source = await asyncio.shield(probe)
                self._check_running()
                self._summary = AccessSummary(root.path, source)
                self._root = root
            return self._summary

    def restricted_root(self) -> Optional["RestrictedRoot"]:
        self._check_running()
        if self.access_policy is not None and self._root is None:
            raise BusinessError(11)
        return self._root

    def validate_book_url(self, book_url: str, config: "ConfigStore") -> str:
        from .._site.mirrors import _configured_origin, book_origin, is_trusted
        from .._site.urls import is_public_book_link

        self.restricted_root()
        if not is_public_book_link(book_url):
            raise BusinessError(41)
        source = book_origin(book_url, _configured_origin(config.base_url))
        if source and not is_trusted(source, config.confirmed_mirror_origin):
            raise BusinessError(41)
        return book_url

    def check_site(self, origin: str) -> None:
        self.restricted_root()
        self._check_origin(origin)

    def check_file_origin(self, origin: str) -> None:
        self.restricted_root()
        if self.access_policy is not None and origin not in self.access_policy.file_origins:
            self._check_origin(origin, file_request=True)

    async def download_parameters(self, options: DownloadOptions) -> DownloadParameters:
        """只解析下载数值，不创建批次或调度资源。重试次数按本次请求确定。"""
        self._check_running()
        retry = options.retry
        if retry is not None:
            _checked_number("retry", retry)
        if self._num_workers is None or retry is None:
            config = await self.config()
            self._check_running()
            # 先检查本次重试次数。并发首次访问共用配置初始化，恢复后再复核上限，
            # 从读取到发布没有挂起点；无效请求不会固定一个尚可修正的已存值。
            if retry is None:
                retry = _checked_number("retry", config.download_number("retry", 3))
            if self._num_workers is None:
                self._num_workers = _checked_number("num_workers", config.download_number("num_workers", 8))
        return DownloadParameters(self._num_workers, retry, self._queue_size, self._history_limit)

    def downloads(self) -> "DownloadTaskManager":
        """同步复用轻量批次记录；队列与消费者由管理器在确需执行时创建。"""
        self._check_running()
        if self._downloads is None:
            from .._scheduling.tasks import DownloadTaskManager

            self._downloads = DownloadTaskManager(self)
        return self._downloads

    async def accounts(self) -> "AccountStore":
        async def open_accounts():
            from .._accounts.store import AccountStore

            return AccountStore(await self.config())

        return await self._resource("accounts", open_accounts)

    async def pool(self) -> "CredentialPool":
        async def open_pool():
            from .._accounts.pool import CredentialPool

            return CredentialPool(await self.accounts())

        return await self._resource("pool", open_pool)

    async def _connection(self, base_url: str, connection: ConnectionOptions) -> "Connection":
        checks = {}
        if self.access_policy is not None:
            self.check_site(base_url)
            checks["before_request"] = self.check_site
        # 已解析的直连计划与普通直连操作应取得同一网关，不能因计划的内部标记拆分等价刷新。
        effective = ConnectionOptions(proxy=connection.proxy, fake_ua=connection.fake_ua)

        async def open_connection():
            from .._site.connection import Connection

            if self._request_slots is None:
                # 站点调用共用名额，不在这里加载下载配置或确定下载并发上限。
                self._request_slots = asyncio.Semaphore(8)
            return await Connection.open(base_url, effective, self._request_slots, before_credentials=self._check_origin, **checks)

        return await self._resource((base_url, effective), open_connection)

    def _check_origin(self, origin: str, *, file_request: bool = False) -> None:
        """探测、等待名额、退避甚至详情的两跳之间都可能切换镜像。不可使用旧授权。"""
        from .._site.mirrors import is_trusted

        self._check_running()
        config = self._ready.get("config")
        if not is_trusted(origin, config.confirmed_mirror_origin if config is not None else None):
            # 本地撤销不是远端登录失效，不能据此将仍有效的 Cookie 标成失效。
            raise BusinessError(51, diagnostic="FILE_ORIGIN_DENIED" if file_request else None)

    async def gateway(self, base_url: str, connection: ConnectionOptions) -> "KmoeGateway":
        return (await self._connection(base_url, connection)).gateway

    async def session(self, base_url: str, connection: ConnectionOptions) -> "ClientSession":
        return (await self._connection(base_url, connection)).session

    async def _resource(self, key: Hashable, factory: Callable[[], Awaitable[_Resource]]) -> _Resource:
        """工厂负责未交付的资源；一旦返回，关闭权就交给作用域。"""
        self._check_running()
        if key in self._ready:
            return self._ready[key]
        task = self._pending.get(key)
        # 失败任务的回调可能尚未获调度；此时已有的新请求可以直接重试。
        if task is None or task.done():
            task = asyncio.create_task(self._initialize(key, factory))
            self._pending[key] = task
            task.add_done_callback(lambda done: self._finished(key, done))
        value = await asyncio.shield(task)
        self._check_running()
        return value

    async def _initialize(self, key, factory):
        self._check_running()
        value = await factory()
        # 依赖先就绪，后入栈的使用者先关闭。即使此刻已停止接收，仍须回收返回值。
        self._cleanup.push_async_callback(value.aclose)
        self._check_running()
        self._ready[key] = value
        return value

    def _finished(self, key, task):
        if self._pending.get(key) is task:
            del self._pending[key]
        if not task.cancelled():
            task.exception()  # 最后一个等待者也可能已取消。

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if self._downloads is not None:
            self._downloads.stop()
        accounts = self._ready.get("accounts")
        if accounts is not None:
            accounts.stop()

    async def aclose(self) -> None:
        self.stop()
        try:
            if self._downloads is not None:
                await self._downloads.aclose()
        finally:
            self._downloads = None
            self.plans.clear()
            await self._close_resources()

    async def _close_resources(self) -> None:
        self._components.clear()
        # 配置读写和根目录探针可能已在线程中进行。仅取消调用方不能代表实际 I/O 完成。
        for key, task in self._pending.items():
            if key not in ("config", "root") and not task.done():
                task.cancel()
        try:
            # 先发出初始化取消，再让两边并行收尾；刷新仍可能使用已就绪的网关。
            accounts = self._ready.get("accounts")
            if accounts is not None:
                await accounts.close_refreshes()
        finally:
            if self._pending:
                await asyncio.gather(*self._pending.values(), return_exceptions=True)
            self._pending.clear()
            self._ready.clear()
            await self._cleanup.aclose()
