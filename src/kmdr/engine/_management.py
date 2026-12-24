"""无状态账号与配置组件。仅依赖当前作用域，访问站点时才选择本次操作的网关。"""

import asyncio

from ._context import component
from ._options import option_key, option_value
from ._site import select_gateway
from .contracts import AccountManager, Configurer
from .errors import BusinessError
from .requests import (
    AccountListRequest,
    AccountRequest,
    AddAccountRequest,
    ClearRequest,
    SetBaseUrlRequest,
    SetOptionsRequest,
    StatusRequest,
    UnsetRequest,
    UpdateAccountRequest,
)
from .views import AccountListResult, AccountRef, AccountView, ConfigView, Notice, OperationResult


@component
class DefaultConfigurer(Configurer):
    async def read(self) -> ConfigView:
        return (await self._context.config()).view()

    async def set_options(self, request: SetOptionsRequest) -> OperationResult:
        config = await self._context.config()
        accepted = {}
        try:
            for key, value in request.options:
                name = option_key(key)
                accepted[name] = await option_value(name, value)
        except BusinessError as error:
            # 沿用顺序校验：只提交出错前的有效前缀，不继续应用后面的输入。
            if accepted:
                result = await config.update_options(accepted)
                if Notice.SAVE_FAILED in result.warnings:
                    error.hint = "此前有效的选项保存失败，已保留在内存中，请重试。"
            raise
        return await config.update_options(accepted)

    async def unset(self, request: UnsetRequest) -> OperationResult:
        config = await self._context.config()
        return await config.unset(option_key(request.key))

    async def clear(self, request: ClearRequest) -> OperationResult:
        if request.target == "option":
            config = await self._context.config()
            return await config.clear_options()
        if request.target not in ("cookie", "all"):
            raise BusinessError(41)
        accounts = await self._context.accounts()
        return await accounts.clear_login() if request.target == "cookie" else await accounts.reset()

    async def set_base_url(self, request: SetBaseUrlRequest) -> OperationResult:
        config = await self._context.config()
        return await config.set_base_url(request.base_url)


@component
class DefaultAccountManager(AccountManager):
    async def status(self, request: StatusRequest) -> AccountView:
        accounts = await self._context.accounts()
        ref = accounts.current()
        if ref is None:
            raise BusinessError(21)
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
        members = pool.members()
        candidates = pool.refresh_candidates(members, force=force)
        if not candidates:
            return pool.summary(members)

        accounts = await self._context.accounts()
        gateway = await select_gateway(self._context, request.connection)
        slots = asyncio.Semaphore(request.num_workers)
        abort_batch = asyncio.Event()

        async def refresh_member(ref: AccountRef) -> tuple[Notice, ...]:
            async with slots:
                return await accounts.refresh_member(ref, gateway, needed=None if force else pool.needs_refresh, abort_batch=abort_batch)

        tasks = [asyncio.create_task(refresh_member(ref)) for ref in candidates]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            # gather 在单项被取消或抛错时不会替本次操作回收其余请求。
            abort_batch.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        failed = frozenset(ref for ref, notices in zip(candidates, results) if Notice.REFRESH_FAILED in notices)
        warnings = (Notice.SAVE_FAILED,) if any(Notice.SAVE_FAILED in notices for notices in results) else ()
        return pool.summary(accounts.members(members), failed=failed, warnings=warnings)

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
