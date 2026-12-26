"""查询工具的公开契约。"""

from ...protocol.contracts import ToolSpec
from ...protocol.results import ToolResult
from . import catalog, details, schema


def query_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            "search_books",
            schema.SearchBooks,
            ToolResult[schema.BooksData],
            catalog.search_books,
            "按非空关键词搜索书籍，页号从 1 开始。返回本页书目和可用于详情及卷检索的书籍链接。",
        ),
        ToolSpec(
            "get_quota",
            schema.GetQuota,
            ToolResult[schema.QuotaData],
            catalog.get_quota,
            "在线查询当前登录账号的可用额度和普通、VIP 分项（MB）。未知值为 null，不是凭证池合计。",
        ),
        ToolSpec(
            "get_book_details",
            schema.GetBookDetails,
            ToolResult[schema.DetailsData],
            details.get_book_details,
            "按可信书链查询书籍资料及各类卷的数量、原序首尾卷名和全书标称大小，不含目录或本地状态。请用 search_volumes 查找卷标识。",
        ),
        ToolSpec(
            "search_volumes",
            schema.SearchVolumes,
            ToolResult[schema.VolumesData],
            details.search_volumes,
            "按可信书链浏览目录，可按卷名子串、类型和索引取交集后分页。连载索引仅匹配起始话数；同名卷请按 id 选择。每页重新查询。",
        ),
    )
