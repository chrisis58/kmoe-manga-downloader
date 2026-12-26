"""单卷执行模板：固定一次身份，取源后只根据来源约束传输，不分派策略名。"""

import asyncio
import subprocess
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Optional

from aiohttp import ClientError

from kmdr.kmoe.client import DownloadSource
from kmdr.kmoe.errors import KmoeError
from kmdr.kmoe.models import BookInfo, VolInfo

from .._accounts.credentials import CredentialSnapshot
from .._scheduling.execution import ExecutionContext, VolumeTask
from .._site import mirrors
from .._site.gateway import KmoeGateway
from .._transfer import files
from .._transfer.request import FileRequest
from ..errors import BusinessError
from ..views import SkipReason, VolumeResult, VolumeState
from .planning import PlannedDownloader


def construct_callback(callback: Optional[str]) -> Optional[Callable[[BookInfo, VolInfo], int]]:
    """沿用用户配置的 1.x 命令模板；在线程中执行，不将命令或异常写入日志。"""
    if not isinstance(callback, str) or not callback.strip():
        return None

    def invoke(book: BookInfo, volume: VolInfo) -> int:
        command = callback.strip().format(b=book, v=volume)
        return subprocess.run(command, shell=True, check=True).returncode

    return invoke


def skipped(task: VolumeTask) -> VolumeResult:
    return VolumeResult(task.volume, VolumeState.SKIPPED, task.task_id, skip_reason=SkipReason.EXISTS)


@dataclass(frozen=True, repr=False)
class FileSource:
    """取源策略只声明本次传输的约束。默认匿名，凭证的接收来源由执行模板限定。"""

    source: DownloadSource = field(repr=False, metadata={"sensitive": True})
    resumable: bool
    use_site_identity: bool = False
    on_response: Optional[Callable[[], None]] = None


class SingleDownloader(PlannedDownloader):
    @abstractmethod
    async def _source(
        self, gateway: KmoeGateway, task: VolumeTask, credential: CredentialSnapshot, confirm_usage: Callable[[], None], validate: Callable[[], None]
    ) -> FileSource: ...

    async def _download_volume(self, task: VolumeTask, context: ExecutionContext) -> VolumeResult:
        # 池模式可能在等待账号名额。预留后再检查路径和实际发送的代次。
        root = self._context.restricted_root()
        if await files.target_exists(task.target_path, root):
            return skipped(task)
        options = task.options
        accounts = await self._context.accounts()
        site = context.site or await mirrors.select_site(self._context, options.connection, book_url=task.book.url, credentials_required=True)
        gateway = site.credential_gateway()
        session = await self._context.session(site.origin, options.connection)
        sent = context.sent or accounts.capture(context.account)

        def validate() -> None:
            self._context._check_origin(site.origin)
            accounts.validate_attempt(sent)

        callback = construct_callback(options.callback)
        try:
            prepared = await self._source(gateway, task, sent.credential, context.confirm_usage, validate)
            request = FileRequest(
                session,
                context.request_slots,
                prepared.source,
                credential_origin=site.origin if prepared.use_site_identity else None,
                confirm_usage=prepared.on_response,
                validate=validate,
                **({"before_request": self._context.check_file_origin} if root is not None else {}),
            )
            warnings = await files.download_file(
                request,
                task.target_path,
                retry_times=options.retry,
                multipart=not options.disable_multi_part and (prepared.resumable or options.try_multi_part),
                resumable=prepared.resumable,
                callback=partial(callback, task.book, task.volume) if callback else None,
                report=context.report,
                feedback=context.feedback,
                root=root,
            )
            if warnings is None:
                return skipped(task)
            return VolumeResult(task.volume, VolumeState.COMPLETED, task.task_id, warnings=warnings)
        except BusinessError as error:
            if error.code == 21:
                for notice in (await accounts.invalidate(sent)).warnings:
                    context.warn(notice)
            raise
        except (ClientError, asyncio.TimeoutError, KmoeError, ValueError):
            diagnostic = "FILE_REQUEST_FAILED"
        except OSError:
            diagnostic = "FILE_IO_FAILED"
        raise BusinessError(51, diagnostic=diagnostic) from None
