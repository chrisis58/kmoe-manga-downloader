"""单卷执行器和策略之间的内部输入，不属于前端契约。"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional, Protocol

from kmdr.kmoe.models import BookInfo, VolInfo

from ..requests import DownloadOptions
from ..views import AccountRef, Notice

if TYPE_CHECKING:
    from .._accounts.store import CredentialUse
    from .._site.mirrors import SelectedSite
    from ..contracts import Downloader


@dataclass(frozen=True)
class VolumeTask:
    """计划绑定的单卷输入。使用生效选项快照，不携带请求的会话、认证协程或可写账号。"""

    task_id: str
    batch_id: str
    book: BookInfo
    volume: VolInfo
    target_path: str
    account: AccountRef
    options: DownloadOptions = field(repr=False)
    implementation: type["Downloader"]


class ProgressReporter(Protocol):
    def __call__(self, phase: str, completed_bytes: int, total_bytes: Optional[int]) -> None:
        """报告本卷有效字节与阶段，不负责判定卷终态。"""


@dataclass(frozen=True, repr=False)
class ExecutionContext:
    """只供本次尝试使用。换号需更换身份与确认函数、重新取源，不改写原任务。

    请求名额由引擎共享，仅在实际文件请求期间持有。confirm_usage 在确认点同步调用，
    同一次尝试的重试与单流回退共享幂等确认函数，预留句柄留在事务拥有者处。
    """

    account: AccountRef
    request_slots: asyncio.Semaphore
    report: ProgressReporter
    confirm_usage: Callable[[], None]
    site: Optional["SelectedSite"] = None  # 池模式在预留前选站，委托复用该次选择。
    warn: Callable[[Notice], None] = lambda notice: None  # 异常和取消也保留本次尝试产生的警告。
    sent: Optional["CredentialUse"] = None  # 预留时已固定的账号和代次，不借用后续换入的凭证。
    feedback: Callable[[str, int], None] = lambda kind, value: None  # 分片完成、重试和回退，仅更新展示状态。
