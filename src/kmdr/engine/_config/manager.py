"""配置组件。只在清理登录或全部重置时协调账号存储。"""

from .._runtime.context import component
from ..contracts import Configurer
from ..errors import BusinessError
from ..requests import ClearRequest, SetBaseUrlRequest, SetOptionsRequest, UnsetRequest
from ..views import ConfigView, Notice, OperationResult
from .options import option_key, option_value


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
