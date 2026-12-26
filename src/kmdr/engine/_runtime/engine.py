"""独占权先于上下文取得，晚于所有资源收尾释放。"""

import asyncio
from types import TracebackType
from typing import TYPE_CHECKING, Optional, TypeVar

from ..errors import BusinessError, ConfigInUseError
from . import exclusive as _exclusive
from .context import Component, EngineContext

if TYPE_CHECKING:
    from ..access import AccessPolicy

_T = TypeVar("_T", bound=Component)


async def _join_close(task: asyncio.Task) -> None:
    """每个退出方独立接收取消，但不能取消共享收尾或在收尾之前返回。"""
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
        except Exception:
            break  # 通过 result 统一传递关闭错误。
    if cancelled is not None:
        if not task.cancelled():
            task.exception()
        raise cancelled
    task.result()


class KmdrEngine:
    """每个实例拥有一次异步作用域。进入时不加载配置，退出后不可重用。"""

    def __init__(
        self,
        *,
        num_workers: Optional[int] = None,
        queue_size: Optional[int] = None,
        history_limit: Optional[int] = None,
        access_policy: Optional["AccessPolicy"] = None,
    ):
        # 只记录显式输入，等取得独占权后再校验。零和 False 都不是缺省。
        limits = {"num_workers": num_workers, "queue_size": queue_size, "history_limit": history_limit}
        self._overrides = {key: value for key, value in limits.items() if value is not None}
        if access_policy is not None:
            self._overrides["access_policy"] = access_policy
        self._loop = None
        self._opening = None
        self._closing = None
        self._context = None

    async def __aenter__(self) -> "KmdrEngine":
        if self._loop is not None:
            if self._closing is None or not self._closing.done():
                raise ConfigInUseError()
            raise BusinessError(11)
        self._loop = asyncio.get_running_loop()
        # 取消等待不能终止线程。将结果交给本循环，由退出路径接管尚未交付的锁。
        self._opening = asyncio.create_task(asyncio.to_thread(_exclusive.acquire))
        try:
            target, _ = await asyncio.shield(self._opening)
            if self._closing is not None:
                raise BusinessError(11)
            self._context = EngineContext(target, **self._overrides)
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def __aexit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        if asyncio.get_running_loop() is not self._loop:
            raise BusinessError(11)
        if self._closing is None:
            if self._context is not None:
                self._context.stop()
            self._closing = asyncio.create_task(self._close())
        try:
            await _join_close(self._closing)
        except Exception:
            # 作用域主体的取消优先；其他退出方仍可取得共享收尾任务的异常。
            if not isinstance(exc_value, asyncio.CancelledError):
                raise

    async def _close(self):
        # 无论取得独占的结果是否已交给进入方，始终只有这里取走并释放句柄。
        opening = self._opening
        if not opening.done():
            await asyncio.gather(opening, return_exceptions=True)
        self._opening = None
        try:
            if self._context is not None:
                await self._context.aclose()
        finally:
            self._context = None
            if not opening.cancelled() and opening.exception() is None:
                _, release = opening.result()
                release()

    def get(self, cls: type[_T]) -> _T:
        """同步取得显式声明的具体组件，同一引擎按类复用。"""
        if self._context is None or self._closing is not None:
            raise BusinessError(11)
        return self._context.get(cls)
