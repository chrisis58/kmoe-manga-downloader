"""书目与当前账号额度查询；不扩展到关注列表、书籍详情或池成员。"""

from __future__ import annotations

from kmdr.engine import BusinessError, CatalogRequest, DefaultAccountManager, DefaultCataloger, QuotaView, RestrictedAccess, StatusRequest

from ...protocol.contracts import ToolContext
from ..shared.books import book_data
from ..shared.identity import authentication
from .schema import GetQuota, SearchBooks


async def search_books(ctx: ToolContext, args: SearchBooks) -> dict:
    async with authentication(ctx) as auth:
        page = await ctx.engine.get(DefaultCataloger).catalog(CatalogRequest(args.keyword, args.page), auth)
    ctx.warn(*page.warnings)
    access = ctx.engine.get(RestrictedAccess)
    for book in page.books:
        try:
            await access.validate_book_url(book.url)
        except BusinessError as error:
            if error.code != 41:
                raise
            # 来源错误出自站点返回值，不是调用者输入有误；整页拒绝，不回显地址。
            raise BusinessError(53, diagnostic="BOOK_URL_INVALID") from None
    return {"books": [book_data(book) for book in page.books], "page": page.page, "total_pages": page.total_pages, "count": page.count}


def _quota(view: QuotaView | None) -> dict | None:
    if view is None:
        return None
    return {"remaining_mb": view.remaining_mb, "total_mb": view.total_mb, "used_mb": view.used_mb, "reset_day": view.reset_day}


async def get_quota(ctx: ToolContext, args: GetQuota) -> dict:
    # status 本身在线验证当前账号，不预先认证或刷新凭证池。
    view = await ctx.engine.get(DefaultAccountManager).status(StatusRequest())
    ctx.warn(*view.warnings)
    return {
        "status": view.status,
        "quota_known": view.quota_known,
        "available_mb": view.available_mb,
        "user_quota": _quota(view.user_quota),
        "vip_quota": _quota(view.vip_quota),
    }
