from dataclasses import FrozenInstanceError, fields

import pytest


def check_models():
    from kmdr import core
    from kmdr.core import structure
    from kmdr.kmoe.models import BookInfo, VolInfo, VolumeType

    assert core.BookInfo is structure.BookInfo is BookInfo
    assert core.VolInfo is structure.VolInfo is VolInfo
    assert core.VolumeType is structure.VolumeType is VolumeType
    assert [f.name for f in fields(BookInfo)] == ["id", "name", "url", "author", "status", "last_update", "tags"]
    assert [f.name for f in fields(VolInfo)] == ["id", "extra_info", "is_last", "vol_type", "index", "name", "pages", "size"]
    assert {key: v.value for key, v in VolumeType.__members__.items()} == {"VOLUME": "單行本", "EXTRA": "番外篇", "SERIALIZED": "連載話"}
    book = core.BookInfo("b", "书", "/c/b.htm", "作者", "", "")
    volume = structure.VolInfo("v", "无", False, VolumeType.SERIALIZED, 11, "卷", 3, 4.0)
    assert book.tags == () and volume.vol_type is core.VolumeType.SERIALIZED
    for item in (book, volume):
        with pytest.raises(FrozenInstanceError):
            item.name = "改名"


def test_models():
    check_models()


def test_overlapping_selections():
    import runpy
    from pathlib import Path

    from kmdr.engine import BookDetails, VolumeSelection

    sample = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples" / "shared_models.py"), run_name="__main__")
    overlap, sample_details = sample["overlap"], sample["sample_details"]
    details = sample_details()
    original = list(details.volumes)
    copy = BookDetails(details.book, original)
    original.clear()
    left, right = overlap(copy)
    assert copy.book is details.book
    assert [v.id for v in left] == ["z", "a"]
    assert [v.id for v in right] == ["a", "b"]
    assert left[1] is right[0] is details.volumes[1]
    assert [v.id for v in copy.volumes] == ["z", "a", "b"]
    chosen = {"a"}
    selection = VolumeSelection(ids=chosen)
    chosen.clear()
    assert selection.ids == {"a"}
    assert VolumeSelection(ids=frozenset()) != VolumeSelection()
