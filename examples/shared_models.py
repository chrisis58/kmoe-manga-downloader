"""离线示例：从同一份详情按 ID 选出两组卷，各自记录状态。"""

from kmdr.engine import BookDetails, VolumeSelection
from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType


def sample_details() -> BookDetails:
    book = BookInfo("b", "示例书", "/c/b.htm", "虚构作者", "", "")
    volumes = tuple(VolInfo(key, "无", False, VolumeType.VOLUME, index, "同名卷", 20, 4.0) for key, index in (("z", 10), ("a", 20), ("b", 30)))
    return BookDetails(book, volumes)


def overlap(details: BookDetails):
    first = VolumeSelection(ids=frozenset({"a", "z"}))
    second = VolumeSelection(ids=frozenset({"b", "a"}))
    # 遍历原详情，而不是遍历选择集合或复制卷对象。
    return tuple(tuple(v for v in details.volumes if v.id in choice.ids) for choice in (first, second))


if __name__ == "__main__":
    left, right = overlap(sample_details())
    assert left[1] is right[0]
    progress = [{v.id: 0 for v in group} for group in (left, right)]
    progress[0]["a"] = 10
    assert progress[1]["a"] == 0
