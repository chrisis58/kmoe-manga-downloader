"""内置取源策略及其固定池模式绑定。策略名只用于预览，不参与执行分支。"""

from .._runtime.context import component
from .failover import FailoverDownloader
from .single import FileSource, SingleDownloader


@component
class ReferViaDownloader(SingleDownloader):
    strategy = "refer"

    async def _source(self, gateway, task, credential, confirm_usage, validate) -> FileSource:
        # 取链可能已计费。正文与分片的重试只能复用取到的来源，不能重放取链。
        source = await gateway.refer_source_for(
            task.book.id,
            task.volume.id,
            credential=credential,
            book_format=task.options.format,
            vip=task.options.vip and credential.vip_quota is not None,
            on_response=confirm_usage,
            validate=validate,
        )
        return FileSource(source, resumable=credential.vip_quota is not None)


@component
class DirectDownloader(SingleDownloader):
    strategy = "direct"

    async def _source(self, gateway, task, credential, confirm_usage, validate) -> FileSource:
        source = gateway.direct_source_for(
            task.book.id,
            task.volume.id,
            credential=credential,
            book_format=task.options.format,
            vip=task.options.vip and credential.vip_quota is not None,
        )
        return FileSource(source, resumable=True, use_site_identity=True, on_response=confirm_usage)


@component
class FailoverReferViaDownloader(FailoverDownloader):
    delegate = ReferViaDownloader


@component
class FailoverDirectDownloader(FailoverDownloader):
    delegate = DirectDownloader
