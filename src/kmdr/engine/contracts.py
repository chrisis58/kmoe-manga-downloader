"""业务实现仅持有稳定依赖。请求、账号和结果属于调用，不能保存在组件上。"""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from ._runtime.context import Component
from ._runtime.engine import KmdrEngine as KmdrEngine
from ._scheduling.execution import ExecutionContext, VolumeTask
from .models import BookDetails, VolumeSelection
from .requests import (
    AccountListRequest,
    AccountRequest,
    AddAccountRequest,
    AuthRequest,
    CatalogRequest,
    ClearRequest,
    DownloadOptions,
    ListRequest,
    SetBaseUrlRequest,
    SetOptionsRequest,
    StatusRequest,
    UnsetRequest,
    UpdateAccountRequest,
)
from .views import (
    AccountListResult,
    AccountRef,
    AccountView,
    AuthResult,
    BatchResult,
    BatchSnapshot,
    CatalogPage,
    ConfigView,
    DownloadPlan,
    OperationResult,
    SubmissionResult,
    VolumeResult,
    VolumeTaskSnapshot,
)

AuthProvider = Callable[[], Awaitable[AuthResult]]


class Authenticator(Component, ABC):
    @abstractmethod
    async def authenticate(self, request: AuthRequest) -> AuthResult:
        """返回本次身份、验证状态及脱敏资料；保存失败随结果警告，凭证无效报 21。"""


@asynccontextmanager
async def shared_auth(authenticator: Authenticator, request: AuthRequest) -> AsyncIterator[AuthProvider]:
    """在单次操作中并行发起认证；调用方以 await auth() 取得同一结果或原始异常。

    单个等待者不拥有认证任务。作用域负责人退出时取消未完成的认证并等待收尾；
    不缓存跨操作结果，也不接管账号存储内部可能共享的刷新任务。
    """
    task = asyncio.create_task(authenticator.authenticate(request))
    active = True

    async def auth() -> AuthResult:
        if not active:
            raise RuntimeError("认证提供者的操作已结束")
        return await asyncio.shield(task)

    try:
        yield auth
    finally:
        active = False
        if not task.done():
            task.cancel()
        # gather 收取认证自身的结果或取消。负责人可能在异步清理期间反复被取消，
        # 每次都重新保护同一个收尾操作，既不再次取消认证，也不提前离开作用域。
        joined = asyncio.gather(task, return_exceptions=True)
        pending_cancel = None
        while not joined.done():
            try:
                await asyncio.shield(joined)
            except asyncio.CancelledError as exc:
                if pending_cancel is None:
                    pending_cancel = exc
        if pending_cancel is not None:
            raise pending_cancel


class Cataloger(Component, ABC):
    @abstractmethod
    async def catalog(self, request: CatalogRequest, auth: AuthProvider) -> CatalogPage:
        """搜索或读取关注列表。合法空页保留分页信息，不用空页代替业务错误。"""


class Lister(Component, ABC):
    @abstractmethod
    async def list(self, request: ListRequest, auth: AuthProvider) -> BookDetails:
        """按明确链接及可选已有资料列卷；受限时可等待本次认证，保留站点卷序。"""


class AccountManager(Component, ABC):
    """管理写入遇到冲突立即抛 AccountBusyError，不等待或覆盖进行中的更新。"""

    @abstractmethod
    async def status(self, request: StatusRequest) -> AccountView:
        """自行在线验证当前登录一次，返回含保存警告的资料；无需先调用 authenticate。"""

    @abstractmethod
    async def list(self, request: AccountListRequest) -> AccountListResult:
        """按需刷新。逐账号报告失败，汇总活跃账号可用额度；任一计入者未知则总额未知。"""

    @abstractmethod
    async def refresh(self, request: AccountListRequest) -> AccountListResult:
        """主动刷新全池（包括禁用记录），返回相同结构的只读结果。"""

    @abstractmethod
    async def add(self, request: AddAccountRequest) -> OperationResult:
        """验证后添加池成员，不替换当前登录。"""

    @abstractmethod
    async def remove(self, request: AccountRequest) -> OperationResult:
        """仅移除池记录，不清除当前登录。"""

    @abstractmethod
    async def update(self, request: UpdateAccountRequest) -> OperationResult:
        """更新指定备注或优先级。"""

    @abstractmethod
    async def use(self, request: AccountRequest) -> OperationResult:
        """设为当前登录，无需重新认证。"""


class Configurer(Component, ABC):
    @abstractmethod
    async def read(self) -> ConfigView:
        """只返回可展示的配置，不返回登录信息或真实代理凭据。"""

    @abstractmethod
    async def set_options(self, request: SetOptionsRequest) -> OperationResult:
        """依序校验和保存，后续无效项不撤销先前成功的设置。"""

    @abstractmethod
    async def unset(self, request: UnsetRequest) -> OperationResult:
        """删除指定下载设置。"""

    @abstractmethod
    async def clear(self, request: ClearRequest) -> OperationResult:
        """清除选项、登录或全部配置；涉及账号时也检查管理冲突。"""

    @abstractmethod
    async def set_base_url(self, request: SetBaseUrlRequest) -> OperationResult:
        """设置镜像，不启动验证请求。"""


class Downloader(Component, ABC):
    """计划绑定当前实现，任务操作则在同一引擎的所有下载实现之间共享。"""

    @abstractmethod
    async def plan(self, account: AccountRef, details: BookDetails, selection: VolumeSelection, options: DownloadOptions) -> DownloadPlan:
        """校验身份归属与选择，复用详情；不取源、不传输、不入队。"""

    @abstractmethod
    async def submit(self, plan: DownloadPlan) -> SubmissionResult:
        """沿用签发时的策略，空选择无标识，全跳过仍有终态。拒绝抛业务错误。

        视图、伪造及跨引擎计划报 InvalidPlanError；容量和目标冲突分别报
        CapacityError 和 PathConflictError。接收后的执行失败由批次结果报告。
        """

    @abstractmethod
    def get_batch(self, batch_id: str) -> BatchSnapshot:
        """同步查询；已结束的失败批次仍是正常结果。"""

    @abstractmethod
    def get_task(self, task_id: str) -> VolumeTaskSnapshot:
        """同步查询卷进度，未知、跨引擎或已淘汰的标识报 RecordUnavailableError。"""

    @abstractmethod
    def watch(self, batch_id: str, *, min_interval: float = 0.25) -> AsyncIterator[BatchSnapshot]:
        """直接 async for。首次读取校验标识和有限非负秒数，零表示不额外限频。

        立即给当前快照，按变化合并更新，终态不节流且只给一次。退出不取消下载。
        """

    @abstractmethod
    async def wait(self, batch_id: str) -> BatchResult:
        """只等待指定批次。取消等待不影响批次，执行失败以带首因的结果返回。"""

    @abstractmethod
    async def cancel_batch(self, batch_id: str) -> BatchSnapshot:
        """请求整批取消并返回当前快照；收尾完成须以查询或等待确认为准。"""

    @abstractmethod
    async def _download_volume(self, task: VolumeTask, context: ExecutionContext) -> VolumeResult:
        """仅供引擎执行一个已绑定策略的卷。调用方不构造 task 或 context。

        task 固定卷、路径与选项；context 限本次尝试，不能缓存在实例中。
        成功发布或按规则跳过分别返回 COMPLETED、SKIPPED 的 VolumeResult。
        恢复机会耗尽后抛 BusinessError，不以进度通知代替结果。取消时等待子任务、
        文件写入和事务收尾，再传播 CancelledError；已发起的发布以实际落盘为准。
        """
