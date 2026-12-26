"""只读业务结果。只列出调用方需要的字段，不携带凭证、连接、执行状态或异常。"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

from ._site.urls import is_public_book_link
from .errors import BusinessError, ErrorInfo


def _expect(value, expected):
    """只嵌入约定的具体类型。子类可添加可写字段，不能靠冻结基类保证安全。"""
    if type(value) is not expected:
        raise TypeError(f"公开结果要求 {expected.__name__}")
    if expected is BookInfo:
        if not is_public_book_link(value.url):
            raise BusinessError(53, diagnostic="BOOK_URL_INVALID")
        _scalars(
            str, value.id, value.name, value.author, value.status, value.last_update, value.region, value.language, value.description, *value.tags
        )
    elif expected is VolInfo:
        _scalars(str, value.id, value.extra_info, value.name)
        _scalars(int, value.index, value.pages)
        _expect(value.is_last, bool)
        _expect(value.vol_type, VolumeType)
        _scalars(float, value.size)


def _scalars(kind, *values):
    # MB 和时间戳也允许普通整数；不接受 bool、带额外状态的子类或底层配额对象。
    allowed = (float, int) if kind is float else (kind,)
    if any(type(value) not in allowed for value in values):
        raise TypeError(f"公开结果要求 {kind.__name__} 标量")


def _optional(kind, *values):
    _scalars(kind, *(value for value in values if value is not None))


def _items(values, expected):
    items = tuple(values)
    for item in items:
        _expect(item, expected)
    return items


class Notice(Enum):
    SAVE_FAILED = "保存失败，本次结果仍可使用"
    REFRESH_FAILED = "账号刷新失败"
    DEGRADED = "本次下载预检降级，额度未知"
    INSUFFICIENT = "余额可能不足"
    CALLBACK_FAILED = "完成回调失败"
    RATIO_RESET = "每个凭证的并发比例必须在 (0, 1] 内，已使用默认值 1.0"
    INCOMPLETE_METADATA = "部分非必要资料缺失"
    FOLLOW_ROWS_SKIPPED = "关注列表中部分记录无法识别，已跳过"
    PROFILE_USER_TOTAL_MISSING = "普通月额度缺失，余额未知（PROFILE_USER_TOTAL_MISSING）"
    ACCOUNT_EXPIRED = "当前账号登录已失效，将尝试其他可用账号"
    QUOTA_REJECTED = "当前账号额度不足，将尝试其他可用账号"


class Verification(Enum):
    ONLINE = "online"
    CACHED = "cached"
    DEGRADED = "degraded"


class AccountRef:
    """仅以对象身份引用本次授权。引擎内部按引用关联身份与降级范围，不以用户名代替。"""

    __slots__ = ("__weakref__",)


@dataclass(frozen=True)
class QuotaView:
    """额度单位为 MB，未知时不返回虚构的零值。"""

    remaining_mb: Optional[float]
    total_mb: Optional[float] = None
    used_mb: Optional[float] = None
    reset_day: Optional[int] = None

    def __post_init__(self):
        _optional(float, self.remaining_mb, self.total_mb, self.used_mb)
        _optional(int, self.reset_day)


@dataclass(frozen=True)
class AccountView:
    username: Optional[str]
    status: str
    available_mb: Optional[float]
    nickname: Optional[str] = None
    level: Optional[int] = None
    order: Optional[int] = None
    note: Optional[str] = None
    last_sync: Optional[float] = None
    user_quota: Optional[QuotaView] = None
    vip_quota: Optional[QuotaView] = None
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _scalars(str, self.status)
        _optional(str, self.username, self.nickname, self.note)
        _optional(float, self.available_mb, self.last_sync)
        _optional(int, self.level, self.order)
        for quota in (self.user_quota, self.vip_quota):
            if quota is not None:
                _expect(quota, QuotaView)
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))

    @property
    def quota_known(self) -> bool:
        return self.available_mb is not None


@dataclass(frozen=True)
class AccountListResult:
    """逐账号刷新警告保留在对应视图，列表级警告包括保存失败。总额只计活跃账号。"""

    accounts: tuple[AccountView, ...]
    total_available_mb: Optional[float]
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _optional(float, self.total_available_mb)
        object.__setattr__(self, "accounts", _items(self.accounts, AccountView))
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))

    @property
    def quota_known(self) -> bool:
        return self.total_available_mb is not None


@dataclass(frozen=True)
class AuthResult:
    account: AccountRef
    verification: Verification
    view: AccountView
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _expect(self.account, AccountRef)
        _expect(self.verification, Verification)
        _expect(self.view, AccountView)
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


@dataclass(frozen=True)
class CatalogPage:
    books: tuple[BookInfo, ...]
    page: Optional[int] = None
    total_pages: Optional[int] = None
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _optional(int, self.page, self.total_pages)
        object.__setattr__(self, "books", _items(self.books, BookInfo))
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))

    @property
    def count(self) -> int:
        return len(self.books)


@dataclass(frozen=True)
class ConfigView:
    """不返回原始选项字典。代理只供展示，回调仅表明是否已配置。"""

    base_url: str
    dest: Optional[str] = None
    format: Optional[str] = None
    retry: Optional[int] = None
    num_workers: Optional[int] = None
    proxy_display: Optional[str] = None
    callback_configured: bool = False

    def __post_init__(self):
        _scalars(str, self.base_url)
        _optional(str, self.dest, self.format, self.proxy_display)
        _optional(int, self.retry, self.num_workers)
        _expect(self.callback_configured, bool)


@dataclass(frozen=True)
class OperationResult:
    changed: bool
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _expect(self.changed, bool)
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


@dataclass(frozen=True)
class QuotaCheck:
    """下载前检查覆盖全部选中项；未知余额不阻止尝试。"""

    required_mb: float
    available_mb: Optional[float]

    def __post_init__(self):
        _scalars(float, self.required_mb)
        _optional(float, self.available_mb)

    @property
    def quota_known(self) -> bool:
        return self.available_mb is not None

    @property
    def insufficient(self) -> bool:
        return self.available_mb is not None and self.available_mb < self.required_mb


@dataclass(frozen=True)
class DownloadPlanView:
    book: BookInfo
    selected: tuple[VolInfo, ...]
    target_path: str
    format: str
    strategy: str
    use_pool: bool
    pending: tuple[VolInfo, ...]
    skipped: tuple[VolInfo, ...]
    estimate_mb: float
    check: QuotaCheck
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _expect(self.book, BookInfo)
        _scalars(str, self.target_path, self.format, self.strategy)
        _expect(self.use_pool, bool)
        _scalars(float, self.estimate_mb)
        _expect(self.check, QuotaCheck)
        for name in ("selected", "pending", "skipped"):
            object.__setattr__(self, name, _items(getattr(self, name), VolInfo))
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


@dataclass(frozen=True, eq=False)
class DownloadPlan:
    """引擎签发的身份引用。只有签发方保留绑定内容；复制视图不能复制执行权。"""

    view: DownloadPlanView

    def __post_init__(self):
        _expect(self.view, DownloadPlanView)


class VolumeState(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


class BatchState(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    STOPPING = "stopping"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SkipReason(Enum):
    EXISTS = "exists"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class VolumeResult:
    volume: VolInfo
    state: VolumeState
    task_id: Optional[str] = None
    error: Optional[ErrorInfo] = None
    skip_reason: Optional[SkipReason] = None
    original_task_id: Optional[str] = None
    original_batch_id: Optional[str] = None
    cancelled_by_failure: bool = False
    warnings: tuple[Notice, ...] = ()
    filename: Optional[str] = None  # 提交时跳过的卷没有任务快照，仍保留目标文件名。

    def __post_init__(self):
        _expect(self.volume, VolInfo)
        _expect(self.state, VolumeState)
        _optional(str, self.task_id, self.original_task_id, self.original_batch_id, self.filename)
        _expect(self.cancelled_by_failure, bool)
        if self.skip_reason is not None:
            _expect(self.skip_reason, SkipReason)
        if self.error is not None:
            _expect(self.error, ErrorInfo)
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


@dataclass(frozen=True)
class BatchSummary:
    selected: int = 0
    completed: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: int = 0

    def __post_init__(self):
        _scalars(int, self.selected, self.completed, self.skipped, self.failed, self.cancelled)


@dataclass(frozen=True)
class BatchResult:
    batch_id: str
    state: BatchState
    volumes: tuple[VolumeResult, ...]
    summary: BatchSummary
    first_failure: Optional[ErrorInfo] = None
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _scalars(str, self.batch_id)
        _expect(self.state, BatchState)
        _expect(self.summary, BatchSummary)
        if self.first_failure is not None:
            _expect(self.first_failure, ErrorInfo)
        object.__setattr__(self, "volumes", _items(self.volumes, VolumeResult))
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


_MAX_PARTS = 100  # 与传输层的分片上限一致，不保留逐次传输事件。


@dataclass(frozen=True)
class VolumeTaskSnapshot:
    """按任务标识而非卷名定位。有效字节数不包括废弃分片，总量允许未知。"""

    task_id: str
    batch_id: str
    volume: VolInfo
    state: VolumeState
    phase: str
    completed_bytes: int = 0
    total_bytes: Optional[int] = None
    result: Optional[VolumeResult] = None
    filename: Optional[str] = None  # 只公开目标文件名，不包含本地目录。
    completed_parts: tuple[int, ...] = ()  # 按完成顺序，编号从 1 开始。
    retry_count: int = 0
    retries_left: Optional[int] = None  # 最近一次重试对应的剩余次数。
    fell_back: bool = False
    notices: tuple[Notice, ...] = ()

    def __post_init__(self):
        _expect(self.volume, VolInfo)
        _expect(self.state, VolumeState)
        _scalars(str, self.task_id, self.batch_id, self.phase)
        _scalars(int, self.completed_bytes)
        _optional(int, self.total_bytes)
        _optional(str, self.filename)
        if self.result is not None:
            _expect(self.result, VolumeResult)
        _scalars(int, self.retry_count)
        _optional(int, self.retries_left)
        _expect(self.fell_back, bool)
        if self.retry_count < 0 or (self.retries_left is not None and self.retries_left < 0):
            raise ValueError("重试次数不能为负数")
        parts = _items(self.completed_parts, int)
        if any(not 1 <= number <= _MAX_PARTS for number in parts):
            raise ValueError("分片编号超出范围")
        object.__setattr__(self, "completed_parts", tuple(dict.fromkeys(parts)))
        object.__setattr__(self, "notices", tuple(dict.fromkeys(_items(self.notices, Notice))))


@dataclass(frozen=True)
class BatchSnapshot:
    batch_id: str
    state: BatchState
    summary: BatchSummary
    tasks: tuple[VolumeTaskSnapshot, ...] = ()
    skipped: tuple[VolumeResult, ...] = ()
    result: Optional[BatchResult] = None

    def __post_init__(self):
        _scalars(str, self.batch_id)
        _expect(self.state, BatchState)
        _expect(self.summary, BatchSummary)
        if self.result is not None:
            _expect(self.result, BatchResult)
        object.__setattr__(self, "tasks", _items(self.tasks, VolumeTaskSnapshot))
        object.__setattr__(self, "skipped", _items(self.skipped, VolumeResult))


@dataclass(frozen=True)
class SubmissionResult:
    """空选择没有快照或标识；非空全跳过也有已结束的快照。"""

    snapshot: Optional[BatchSnapshot]
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        if self.snapshot is not None:
            _expect(self.snapshot, BatchSnapshot)
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))

    @property
    def batch_id(self) -> Optional[str]:
        return self.snapshot.batch_id if self.snapshot else None

    @property
    def summary(self) -> BatchSummary:
        return self.snapshot.summary if self.snapshot else BatchSummary()

    @property
    def skipped(self) -> tuple[VolumeResult, ...]:
        return self.snapshot.skipped if self.snapshot else ()
