"""无状态账号管理组件。只有需要访问站点时才选择网关。"""

from .._runtime.context import component
from .._site.mirrors import select_gateway
from ..contracts import AccountManager
from ..errors import BusinessError
from ..requests import AccountListRequest, AccountRequest, AddAccountRequest, StatusRequest, UpdateAccountRequest
from ..views import AccountListResult, AccountView, OperationResult


@component
class DefaultAccountManager(AccountManager):
    async def status(self, request: StatusRequest) -> AccountView:
        accounts = await self._context.accounts()
        ref = await accounts.current_for_update()
        gateway = await select_gateway(self._context, request.connection)
        return await accounts.status(ref, gateway)

    async def list(self, request: AccountListRequest) -> AccountListResult:
        return await self._list(request, force=False)

    async def refresh(self, request: AccountListRequest) -> AccountListResult:
        return await self._list(request, force=True)

    async def _list(self, request: AccountListRequest, *, force: bool) -> AccountListResult:
        if type(request.num_workers) is not int or request.num_workers < 1:
            raise BusinessError(41, diagnostic="num_workers")
        pool = await self._context.pool()
        return await pool.refresh(self._context, request, force=force)

    async def add(self, request: AddAccountRequest) -> OperationResult:
        accounts = await self._context.accounts()
        if not accounts.can_add(request):
            return OperationResult(False)
        gateway = await select_gateway(self._context, request.connection)
        return await accounts.add(request, gateway)

    async def remove(self, request: AccountRequest) -> OperationResult:
        accounts = await self._context.accounts()
        return await accounts.remove(request.username)

    async def update(self, request: UpdateAccountRequest) -> OperationResult:
        accounts = await self._context.accounts()
        return await accounts.update(request)

    async def use(self, request: AccountRequest) -> OperationResult:
        accounts = await self._context.accounts()
        return await accounts.use(request.username)
