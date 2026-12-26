"""批次查询与取消工具的公开契约。"""

from ...protocol.contracts import ToolSpec
from ...protocol.results import ToolResult
from ..shared.snapshots import BatchData, TaskData
from . import cancel, progress, schema


def batch_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            "get_progress",
            schema.GetProgress,
            ToolResult[BatchData | TaskData],
            progress.get_progress,
            "按批次或卷任务标识读取当前快照。失败批次可查首因；历史会被淘汰，重启后不恢复。",
        ),
        ToolSpec(
            "cancel_batch",
            schema.CancelBatch,
            ToolResult[BatchData],
            cancel.cancel_batch,
            "按批次标识取消本批拥有的未完成任务。stopping 表示收尾中，请继续查询；不取消重复项的原批次。",
        ),
    )
