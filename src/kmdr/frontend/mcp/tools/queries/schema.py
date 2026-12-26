"""书目、详情、书内检索与当前账号配额的输入和结果。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ...protocol.inputs import Arguments, Omittable, Positive
from ...protocol.results import Output
from ..shared.books import BookArguments, BookData, VolumeData, VolumeFilterType

_Keyword = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"\S")]


class SearchBooks(Arguments):
    keyword: _Keyword
    page: Positive = 1


class GetBookDetails(BookArguments):
    pass


class SearchVolumes(BookArguments):
    keyword: Omittable[_Keyword]
    type: VolumeFilterType = "all"
    indices: Omittable[list[int]]
    page: Positive = 1
    page_size: int = Field(default=20, ge=1, le=100)


class GetQuota(Arguments):
    pass


class BooksData(Output):
    books: list[BookData]
    page: int | None
    total_pages: int | None
    count: int


class _BookDetails(BookData):
    region: str
    language: str
    description: str


class _Group(Output):
    count: int
    first: str | None
    last: str | None


class _VolumeSummary(Output):
    total: int
    total_size_mb: float
    volume: _Group
    extra: _Group
    serialized: _Group


class DetailsData(Output):
    book: _BookDetails
    volume_summary: _VolumeSummary


class VolumesData(Output):
    total: int
    page: int
    page_size: int
    volumes: list[VolumeData]


class _Quota(Output):
    remaining_mb: float | None
    total_mb: float | None
    used_mb: float | None
    reset_day: int | None


class QuotaData(Output):
    status: Literal["active", "invalid", "quota_exceeded", "disabled", "temporarily", "unknown"]
    quota_known: bool
    available_mb: float | None
    user_quota: _Quota | None
    vip_quota: _Quota | None
