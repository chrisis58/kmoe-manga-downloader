"""每次工具调用独立验证当前登录，不把本机登录或客户端身份留在服务对象上。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from kmdr.engine import (
    AuthProvider,
    AuthRequest,
    AuthResult,
    BookDetails,
    DefaultAuthenticator,
    DefaultLister,
    ListRequest,
    RestrictedAccess,
    shared_auth,
)

from ...protocol.contracts import ToolContext


@asynccontextmanager
async def authentication(ctx: ToolContext, *, for_download: bool = False) -> AsyncIterator[AuthProvider]:
    """先取得身份，即使后续的详情页可匿名读取，也不绕过登录验证。"""
    async with shared_auth(ctx.engine.get(DefaultAuthenticator), AuthRequest(for_download=for_download)) as auth:
        identity = await auth()
        ctx.warn(*identity.warnings)
        yield auth


async def load_details(ctx: ToolContext, book_url: str, *, for_download: bool = False) -> tuple[AuthResult, BookDetails]:
    """先验证输入，再访问站点；受限页重查和计划准备复用本次身份。"""
    url = await ctx.engine.get(RestrictedAccess).validate_book_url(book_url)
    async with authentication(ctx, for_download=for_download) as auth:
        details = await ctx.engine.get(DefaultLister).list(ListRequest(url), auth)
        ctx.warn(*details.warnings)
        return await auth(), details
