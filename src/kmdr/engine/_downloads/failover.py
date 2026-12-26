"""账号池委托：只管理候选、预留、换号和收尾，不解释取源方式。"""

from abc import abstractmethod
from dataclasses import replace

from .._scheduling.execution import ExecutionContext, VolumeTask
from .._site import mirrors
from .._transfer.files import _file_io, target_exists
from ..errors import BusinessError
from ..views import Notice, VolumeResult
from .planning import PlannedDownloader
from .single import SingleDownloader, skipped


class FailoverDownloader(PlannedDownloader):
    """固定委托在执行时才从当前引擎取得；预览直接读取类上的策略描述。"""

    use_pool = True

    @property
    @abstractmethod
    def delegate(self) -> type[SingleDownloader]: ...

    @property
    def strategy(self) -> str:
        return self.delegate.strategy

    async def _download_volume(self, task: VolumeTask, context: ExecutionContext) -> VolumeResult:
        if await target_exists(task.target_path, self._context.restricted_root()):
            return skipped(task)
        accounts = await self._context.accounts()
        pool = await self._context.pool()
        parameters = await self._context.download_parameters(task.options)
        site = await mirrors.select_site(self._context, task.options.connection, book_url=task.book.url, credentials_required=True)
        gateway = site.credential_gateway()
        delegate = self._context.get(self.delegate)
        try:
            for ref in pool.candidates(context.account):
                async with pool.attempt(
                    ref, task.volume.size or 0.0, gateway, parameters.num_workers, task.options.per_cred_ratio, warn=context.warn
                ) as tx:
                    if tx is None:
                        continue
                    attempt = replace(context, account=tx.account, confirm_usage=tx.commit, site=site, sent=tx.sent)
                    try:
                        result = await delegate._download_volume(task, attempt)
                    except BusinessError as error:
                        if error.code == 22:
                            context.warn(Notice.QUOTA_REJECTED)
                            await pool.exhausted(tx, gateway, warn=context.warn)
                        elif error.code == 21:  # 委托已按实际发送的身份处理失效。
                            context.warn(Notice.ACCOUNT_EXPIRED)
                        else:
                            raise
                        continue
                    break
            else:
                raise BusinessError(23)
        finally:
            # 已经发布的卷不能因收尾保存期间收到取消而被改判。
            for notice in await _file_io(accounts.save(), settle=True):
                context.warn(notice)
        return result
