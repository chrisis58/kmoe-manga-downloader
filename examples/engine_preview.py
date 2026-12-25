"""不导入终端的调用方。离线演练：python -B -m tests.offline -q tests/integration/check_headless.py。"""

from kmdr import engine as api


async def preview(engine: api.KmdrEngine, keyword: str, book_id: str, volume_ids: frozenset[str]):
    """复用已登录的引擎；调用方明确选书和卷。只返回公开视图，不提交计划。"""
    login = engine.get(api.DefaultAuthenticator)
    catalog = engine.get(api.DefaultCataloger)
    lister = engine.get(api.DefaultLister)
    async with api.shared_auth(login, api.AuthRequest(for_download=True)) as auth:
        page = await catalog.catalog(api.CatalogRequest(keyword), auth)
        book = next((item for item in page.books if item.id == book_id), None)
        if book is None:
            return None
        details = await lister.list(api.ListRequest(book.url, book), auth)
        identity = await auth()
    downloader = engine.get(api.ReferViaDownloader)
    plan = await downloader.plan(identity.account, details, api.VolumeSelection(ids=volume_ids), api.DownloadOptions())
    return plan.view, identity.warnings + page.warnings + details.warnings + plan.view.warnings
