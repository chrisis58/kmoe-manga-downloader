"""只从本次详情读取资料和卷序；不持有跨请求目录，也不检查下载状态。"""

from kmdr.kmoe.models import VolInfo, VolumeType

from ...protocol.contracts import ToolContext
from ..shared.books import book_data, volume_data
from ..shared.identity import load_details
from .schema import GetBookDetails, SearchVolumes


def _volume_summary(volumes: tuple[VolInfo, ...]) -> dict:
    groups = {kind.name.lower(): {"count": 0, "first": None, "last": None} for kind in VolumeType}
    size = 0.0
    for volume in volumes:
        group = groups[volume.vol_type.name.lower()]
        if not group["count"]:
            group["first"] = volume.name
        group["count"] += 1
        group["last"] = volume.name
        size += volume.size
    return {"total": len(volumes), "total_size_mb": size, **groups}


async def get_book_details(ctx: ToolContext, args: GetBookDetails) -> dict:
    _, details = await load_details(ctx, args.book_url)
    book = details.book
    return {
        "book": {**book_data(book), "region": book.region, "language": book.language, "description": book.description},
        "volume_summary": _volume_summary(details.volumes),
    }


async def search_volumes(ctx: ToolContext, args: SearchVolumes) -> dict:
    _, details = await load_details(ctx, args.book_url)
    keyword = args.keyword.casefold() if args.keyword else None
    indices = set(args.indices) if args.indices is not None else None
    start = (args.page - 1) * args.page_size
    total = 0
    page = []
    for volume in details.volumes:
        if args.type != "all" and volume.vol_type.name.lower() != args.type:
            continue
        if indices is not None and volume.index not in indices:
            continue
        if keyword is not None and keyword not in volume.name.casefold():
            continue
        # 只投影本页，但要继续扫描后续记录以取得分页前总数。
        if start <= total < start + args.page_size:
            page.append(volume_data(volume))
        total += 1
    return {"total": total, "page": args.page, "page_size": args.page_size, "volumes": page}
