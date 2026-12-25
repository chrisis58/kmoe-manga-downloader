"""交互选择使用展示行号，命令行卷号使用站点索引。实际筛选交给下载器。"""

from abc import ABC, abstractmethod
from argparse import Namespace
from typing import Optional

from rich.prompt import IntPrompt, Prompt
from rich.text import Text

from kmdr.engine import BookDetails, BusinessError, CatalogPage, VolumeSelection
from kmdr.kmoe.models import BookInfo, VolumeType

from .output import Terminal
from .registry import LocalRegistry
from .tables import show_books, show_volumes


def _invalid_volume(hint: str) -> BusinessError:
    error = BusinessError(12)
    error.hint = hint
    return error


def resolve_volume(volume: str) -> Optional[set[int]]:
    if volume == "all":
        return None
    result = set()
    for item in volume.split(","):
        if item == "all":
            continue
        first, separator, last = item.strip().partition("-")
        last = last.strip() if separator else first
        if not first.strip().isdecimal() or not last.isdecimal():
            raise _invalid_volume("卷号格式无效，请使用 all、1,2,3 或 1-3,5")
        try:
            start, end = int(first), int(last)
        except ValueError:
            raise _invalid_volume("卷号过长，请检查输入") from None
        if start < 1 or end < 1:
            raise _invalid_volume("卷号必须大于 0")
        if end < start:
            raise _invalid_volume("起始卷号必须小于或等于结束卷号")
        result.update(range(start, end + 1))
    return result


def choose_book(page: CatalogPage, terminal: Terminal) -> BookInfo:
    if not page.books:
        raise BusinessError(42)
    terminal.require_input("请用 -l 指定书籍链接")
    show_books(terminal, page)
    index = IntPrompt.ask(
        "请选择要下载的书籍序号",
        choices=[str(i) for i in range(1, page.count + 1)],
        show_choices=False,
        show_default=False,
        console=terminal.console,
    )
    return page.books[index - 1]


class Picker(ABC):
    @abstractmethod
    def pick(self, args: Namespace, details: BookDetails, terminal: Terminal) -> VolumeSelection:
        """返回本次操作中的行号选择或筛选条件。"""


PICKERS = LocalRegistry[Picker]("选卷方式")


@PICKERS.register(hasattrs={"volume"})
class ArgsFilterPicker(Picker):
    def pick(self, args: Namespace, details: BookDetails, terminal: Terminal) -> VolumeSelection:
        types = {"vol": VolumeType.VOLUME, "extra": VolumeType.EXTRA, "seri": VolumeType.SERIALIZED, "all": None}
        indices = resolve_volume(args.volume)
        return VolumeSelection(
            vol_type=types[args.vol_type],
            indices=None if indices is None else frozenset(indices),
            max_size=args.max_size,
            limit=args.limit,
        )


@PICKERS.register(order=99)
class DefaultVolPicker(Picker):
    def pick(self, args: Namespace, details: BookDetails, terminal: Terminal) -> VolumeSelection:
        terminal.require_input("请用 -v 指定卷号或 all")
        show_volumes(terminal, details)
        choice = Prompt.ask(Text("请选择要下载的卷序号 (例如 'all', '1,2,3', '1-3,4-6')", style="green"), default="all", console=terminal.console)
        rows = resolve_volume(choice)
        ids = frozenset(volume.id for index, volume in enumerate(details.volumes, 1) if rows is None or index in rows)
        return VolumeSelection(ids=ids)
