"""提交本次调用的可信计划，只返回接收时的不可变快照。"""

from ...protocol.contracts import ToolContext
from ..shared.snapshots import skipped_data, summary_data, task_data
from .planning import prepare, target_dir
from .schema import Download


async def submit_download(ctx: ToolContext, args: Download) -> dict:
    downloader, plan = await prepare(ctx, args)
    directory = target_dir(ctx, plan)
    receipt = await downloader.submit(plan)
    ctx.warn(*receipt.warnings)
    # 空选没有快照；非空全跳过仍有独立批次和终态。不要再查询可能已变化的进度。
    snapshot = receipt.snapshot
    return {
        "batch_id": receipt.batch_id,
        "state": snapshot.state.value if snapshot else None,
        "summary": summary_data(receipt.summary),
        "skipped": [skipped_data(item) for item in receipt.skipped],
        "tasks": [task_data(task) for task in snapshot.tasks] if snapshot else [],
        "target_dir": directory,
    }
