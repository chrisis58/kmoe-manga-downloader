"""预览只投影本次计划视图，不保留执行权或触发提交。"""

from ...protocol.contracts import ToolContext
from ..shared.books import book_data, volume_data
from .planning import prepare, target_dir
from .schema import Download


async def plan_download(ctx: ToolContext, args: Download) -> dict:
    _, plan = await prepare(ctx, args)
    view = plan.view
    check = view.check
    return {
        "book": book_data(view.book),
        "selected": [volume_data(volume) for volume in view.selected],
        "pending": [volume_data(volume) for volume in view.pending],
        "skipped": [volume_data(volume) for volume in view.skipped],
        "target_dir": target_dir(ctx, plan),
        "format": view.format,
        "method": view.strategy,
        "use_pool": view.use_pool,
        # 预计用量仅覆盖待下载项，预检仍按全部选中项计算。
        "estimate_mb": view.estimate_mb,
        "check": {
            "required_mb": check.required_mb,
            "available_mb": check.available_mb,
            "quota_known": check.quota_known,
            "insufficient": check.insufficient,
        },
        "summary": {"selected": len(view.selected), "pending": len(view.pending), "skipped": len(view.skipped)},
    }
