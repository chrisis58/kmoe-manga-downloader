from dataclasses import dataclass
from typing import Optional

from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

from .views import Notice, _expect, _items


@dataclass(frozen=True)
class BookDetails:
    """一次详情查询的结果。只固定容器，不复制书籍和卷。"""

    book: BookInfo
    volumes: tuple[VolInfo, ...]
    warnings: tuple[Notice, ...] = ()

    def __post_init__(self):
        _expect(self.book, BookInfo)
        object.__setattr__(self, "volumes", _items(self.volumes, VolInfo))
        object.__setattr__(self, "warnings", _items(self.warnings, Notice))


@dataclass(frozen=True)
class VolumeSelection:
    """明确 ID 或筛选条件。None 表示不限，空集合表示未选中；索引不是展示行号。"""

    ids: Optional[frozenset[str]] = None
    vol_type: Optional[VolumeType] = None
    indices: Optional[frozenset[int]] = None
    max_size: Optional[float] = None
    limit: Optional[int] = None

    def __post_init__(self):
        if self.ids is not None:
            object.__setattr__(self, "ids", frozenset(self.ids))
        if self.indices is not None:
            object.__setattr__(self, "indices", frozenset(self.indices))
