"""单个账号存储持有的在途验证。只共享仍在执行的任务，不缓存任务结果。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Optional, TypeVar

from .._runtime.engine import _join_close
from ..errors import BusinessError, ErrorInfo
from ..views import Notice
from .credentials import CredentialSnapshot

if TYPE_CHECKING:
    from .._site.gateway import KmoeGateway
    from .store import _Reference

_T = TypeVar("_T")


class Scope(Enum):
    ONLINE = auto()  # 必须在线，更新已有来源。
    IF_NEEDED = auto()  # 等待其他刷新后可重新判断时效。
    LOGIN = auto()  # 认证自动保存还需同步或增加成员。
    TEMPORARY = auto()  # 不得改变已保存身份。


@dataclass(frozen=True)
class Requirement:
    scope: Scope
    for_download: bool = False


@dataclass(frozen=True, repr=False)
class Refreshed:
    credential: CredentialSnapshot
    generation: object
    warnings: tuple[Notice, ...] = ()
    failure: Optional[ErrorInfo] = None
    grant: Optional["_Reference"] = None
    source_generation: Optional[object] = None


@dataclass(repr=False)
class _Flight:
    gateway: "KmoeGateway"
    requirement: Requirement
    task: asyncio.Task
    affected: frozenset[object]
    waiters: int = 0
    cancelling: bool = False

    def cancel(self) -> None:
        if not self.cancelling:
            self.cancelling = True
            self.task.cancel()


class Refreshes:
    def __init__(self):
        self._stopped = False
        self._active: dict[object, _Flight] = {}
        self._private: dict[asyncio.Task, bool] = {}
        self._draining = None

    def check_running(self) -> None:
        if self._stopped:
            raise BusinessError(11)

    def updating(self, keys: frozenset[object]) -> bool:
        """空集合代表全部账号。登记属于真实执行者，不随等待者退出而释放。"""
        return any(not flight.task.done() and (not keys or keys & flight.affected) for flight in self._active.values())

    def stop(self) -> None:
        self._stopped = True

    async def private(self, execute: Callable[[], Awaitable[_T]]) -> _T:
        """独立口令验证归当前调用者，不共享；同样在关闭连接前收回。"""
        self.check_running()
        task = asyncio.create_task(execute())
        self._private[task] = False
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            self._cancel_private(task)
            await _join_close(task)
            raise
        finally:
            del self._private[task]

    def _cancel_private(self, task: asyncio.Task) -> None:
        if not self._private[task]:
            self._private[task] = True
            task.cancel()

    async def close(self) -> None:
        self.stop()
        if self._draining is None:
            for flight in self._active.values():
                flight.cancel()
            for task in self._private:
                self._cancel_private(task)
            self._draining = asyncio.create_task(self._drain())
        await _join_close(self._draining)

    async def _drain(self) -> None:
        await asyncio.gather(*self._private, *(flight.task for flight in self._active.values()), return_exceptions=True)

    def _finished(self, identity: object, task: asyncio.Task) -> None:
        flight = self._active.get(identity)
        if flight is not None and flight.task is task:
            del self._active[identity]
        if not task.cancelled():
            task.exception()  # 可能已经没有等待者接收异常。

    async def run(
        self,
        identity: object,
        gateway: "KmoeGateway",
        requirement: Requirement,
        execute: Callable[[], Awaitable[Refreshed]],
        abort_batch: Optional[asyncio.Event],
        affected: frozenset[object] = frozenset(),
    ) -> Optional[Refreshed]:
        """返回 None 表示不同条件的前序请求已收尾，调用方应重新解析身份和时效。"""
        self.check_running()
        flight = self._active.get(identity)
        if flight is None or flight.task.done():
            task = asyncio.create_task(execute())
            flight = self._active[identity] = _Flight(gateway, requirement, task, affected)
            task.add_done_callback(lambda done: self._finished(identity, done))
        elif flight.cancelling or flight.gateway is not gateway or flight.requirement != requirement:
            # 实际网关由当前引擎按生效站点和连接选项唯一装配。不同条件不继承结果或异常。
            await asyncio.wait((flight.task,))
            return None

        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            # 只有整次列表因成员异常中止时才回收没有其他使用者的同批请求。
            if abort_batch is not None and abort_batch.is_set() and not flight.waiters and not flight.task.done() and not self._stopped:
                flight.cancel()
                await asyncio.wait((flight.task,))
