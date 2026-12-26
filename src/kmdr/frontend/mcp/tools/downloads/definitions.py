"""预览和提交共享输入模型，各自声明输出与执行入口。"""

from ...protocol.contracts import ToolSpec
from ...protocol.results import ToolResult
from . import preview, schema, submission


def download_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            "plan_download",
            schema.Download,
            ToolResult[schema.PlanData],
            preview.plan_download,
            "预览本次选卷、目标目录和额度检查，不提交。指定卷 ID 或筛选条件；全选请显式设置 type=all。",
        ),
        ToolSpec(
            "submit_download",
            schema.Download,
            ToolResult[schema.SubmissionData],
            submission.submit_download,
            "确认后才提交。重新检查书卷和文件，不沿用预览结果；可能消耗额度，返回接收回执而非完成证明。",
        ),
    )
