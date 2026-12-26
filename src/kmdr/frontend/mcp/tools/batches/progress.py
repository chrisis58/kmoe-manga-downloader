"""只读取本次服务保留的快照，不重新认证、等待或接管下载。"""

from kmdr.engine import BatchSnapshot, ReferViaDownloader

from ...protocol.contracts import ToolContext
from ..shared.snapshots import batch_data, task_data
from .schema import GetProgress


def project_batch(ctx: ToolContext, batch: BatchSnapshot) -> dict:
    """查询与取消返回同一批次投影，收尾前也保留已出现的卷级警告。"""
    for task in batch.tasks:
        ctx.warn(*task.notices)
    if batch.result is not None:
        ctx.warn(*batch.result.warnings)
    return batch_data(batch)


async def get_progress(ctx: ToolContext, args: GetProgress) -> dict:
    downloader = ctx.engine.get(ReferViaDownloader)
    if args.batch_id is not None:
        return project_batch(ctx, downloader.get_batch(args.batch_id))

    task = downloader.get_task(args.task_id)
    ctx.warn(*task.notices)
    if task.result is not None:
        ctx.warn(*task.result.warnings)
    return task_data(task)
