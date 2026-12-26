"""仅装配显式选定的工具组，不扫描目录或载入外部插件。"""

from ..protocol.contracts import ToolSpec
from .batches.definitions import batch_tools
from .downloads.definitions import download_tools
from .queries.definitions import query_tools


def builtins() -> tuple[ToolSpec, ...]:
    return (*query_tools(), *download_tools(), *batch_tools())
