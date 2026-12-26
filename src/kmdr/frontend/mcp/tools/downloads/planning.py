"""预览和提交使用同一套映射，但每次均重新查询并生成当前引擎的计划。"""

from pathlib import Path

from kmdr.engine import (
    BusinessError,
    DefaultConfigurer,
    DirectDownloader,
    Downloader,
    DownloadOptions,
    DownloadPlan,
    FailoverDirectDownloader,
    FailoverReferViaDownloader,
    ReferViaDownloader,
    VolumeSelection,
)
from kmdr.kmoe.models import VolumeType

from ...protocol.contracts import ToolContext
from ...protocol.results import CALLBACK_DISABLED
from ..shared.identity import load_details
from .schema import Download

_STRATEGIES = {
    ("refer", False): ReferViaDownloader,
    ("refer", True): FailoverReferViaDownloader,
    ("direct", False): DirectDownloader,
    ("direct", True): FailoverDirectDownloader,
}


def _selection(args: Download) -> VolumeSelection:
    if args.volume_ids is not None:
        return VolumeSelection(ids=frozenset(args.volume_ids))
    filters = args.filters
    if filters is None:
        raise BusinessError(41, diagnostic="selection")
    return VolumeSelection(
        vol_type=VolumeType[filters.type.upper()] if filters.type not in (None, "all") else None,
        indices=None if filters.indices is None else frozenset(filters.indices),
        max_size=filters.max_size_mb,
        limit=filters.limit,
    )


def target_dir(ctx: ToolContext, plan: DownloadPlan) -> str:
    """只接受规划在固定根下生成的单层书名目录，不向远端输出本机路径。"""
    directory = Path(plan.view.target_path)
    if directory.parent != Path(ctx.startup.path) or not directory.name or directory.name == "..":
        raise BusinessError(41, diagnostic="dest")
    return directory.name


async def prepare(ctx: ToolContext, args: Download) -> tuple[Downloader, DownloadPlan]:
    identity, details = await load_details(ctx, args.book_url, for_download=True)
    if (await ctx.engine.get(DefaultConfigurer).read()).callback_configured:
        ctx.warn(CALLBACK_DISABLED)
    options = DownloadOptions(
        format=args.format,
        vip=args.vip,
        callback="",  # None 会继承用户的本机命令，空字符串才是明确禁用。
        try_multi_part=args.multipart == "try",
        disable_multi_part=args.multipart == "disable",
    )
    downloader = ctx.engine.get(_STRATEGIES[args.method, args.use_pool])
    plan = await downloader.plan(identity.account, details, _selection(args), options)
    ctx.warn(*plan.view.warnings)
    return downloader, plan
