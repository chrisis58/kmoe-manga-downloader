"""仅按原批次标识请求停止，不把取消受理当作清理完成。"""

from kmdr.engine import ReferViaDownloader

from ...protocol.contracts import ToolContext
from .progress import project_batch
from .schema import CancelBatch


async def cancel_batch(ctx: ToolContext, args: CancelBatch) -> dict:
    downloader = ctx.engine.get(ReferViaDownloader)
    return project_batch(ctx, await downloader.cancel_batch(args.batch_id))
