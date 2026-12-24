"""协议与业务共享的书卷数据，不保存选择、进度或执行状态。"""

from dataclasses import dataclass
from enum import Enum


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
    id: str
    name: str
    url: str
    author: str
    status: str
    last_update: str
    tags: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "tags", tuple(self.tags))
