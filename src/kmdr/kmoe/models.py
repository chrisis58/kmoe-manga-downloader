"""协议与业务共享的书卷数据，不保存选择、进度或执行状态。"""

from dataclasses import dataclass
from enum import Enum


class IncompleteRows(tuple):
    """关注或卷列表的非致命解析降级标记，仍可按原元组接口读取。

    关注列表表示有记录被跳过，卷列表表示有页数解析失败。只标记本次结果，
    不附加原始坏行，也不改变保留下来的书卷对象。
    """

    __slots__ = ()


class VolumeType(Enum):
    VOLUME = "單行本"
    EXTRA = "番外篇"
    SERIALIZED = "連載話"


@dataclass(frozen=True)
class VolInfo:
    """卷大小单位为 MB。索引从 1 开始，连载卷以起始话数为索引。"""

    id: str
    extra_info: str
    is_last: bool
    vol_type: VolumeType
    index: int
    name: str
    pages: int
    size: float


@dataclass(frozen=True)
class BookInfo:
    """共享书籍资料。详情扩展字段均为字符串，未取得时留空；简介只含纯文本。"""

    id: str
    name: str
    url: str
    author: str
    status: str
    last_update: str
    tags: tuple[str, ...] = ()
    region: str = ""
    language: str = ""
    description: str = ""

    def __post_init__(self):
        object.__setattr__(self, "tags", tuple(self.tags))
