"""查询和下载共用的书链参数、书籍与卷资料白名单。"""

from __future__ import annotations

from typing import Literal

from kmdr.kmoe.models import BookInfo, VolInfo

from ...protocol.inputs import Arguments, NonBlank
from ...protocol.results import Output

VolumeFilterType = Literal["all", "volume", "extra", "serialized"]


class BookArguments(Arguments):
    book_url: NonBlank


class _Book(Output):
    id: str
    url: str
    name: str
    author: str
    status: str
    last_update: str
    tags: list[str]


class _Volume(Output):
    id: str
    name: str
    type: Literal["volume", "extra", "serialized"]
    index: int
    size_mb: float
    pages: int
    is_last: bool


# 跨组引用不依赖私有类名，发现结果中的 $defs 仍为原名。
BookData = _Book
VolumeData = _Volume


def book_data(book: BookInfo) -> dict:
    return {
        "id": book.id,
        "url": book.url,
        "name": book.name,
        "author": book.author,
        "status": book.status,
        "last_update": book.last_update,
        "tags": list(book.tags),
    }


def volume_data(volume: VolInfo) -> dict:
    return {
        "id": volume.id,
        "name": volume.name,
        "type": volume.vol_type.name.lower(),
        "index": volume.index,
        "size_mb": volume.size,
        "pages": volume.pages,
        "is_last": volume.is_last,
    }
