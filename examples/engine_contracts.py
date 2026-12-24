"""离线调用样例：仅操作公开组件、请求和结果，不读取引擎状态或会话。"""

import asyncio

from kmdr import engine as api


async def run(scope: api.KmdrEngine, *, accounts, config, login, search, details, download):
    async with scope as engine:
        manager = engine.get(accounts)
        status = await manager.status(api.StatusRequest())  # 独立在线查询，不需要先认证。
        members = await manager.list(api.AccountListRequest())
        settings = await engine.get(config).read()

        # 另一项业务：一次认证可同时供目录、详情及当前下载使用。
        async with api.shared_auth(engine.get(login), api.AuthRequest(for_download=True)) as auth:
            page = await engine.get(search).catalog(api.CatalogRequest("示例"), auth)
            if not page.books:
                return None
            book = page.books[0]
            info = await engine.get(details).list(api.ListRequest(book.url, book), auth)
            downloader = engine.get(download)
            selection = api.VolumeSelection(ids=frozenset(v.id for v in info.volumes))
            plan = await downloader.plan((await auth()).account, info, selection, api.DownloadOptions(format=settings.format))
            if plan.view.check.insufficient:
                return None  # 是否继续由调用方决定。
            accepted = await downloader.submit(plan)

        batch_id = accepted.batch_id
        if batch_id is None:
            return accepted.summary
        current = downloader.get_batch(batch_id)
        for task in current.tasks:
            assert downloader.get_task(task.task_id).batch_id == batch_id
        async for snapshot in downloader.watch(batch_id):
            if snapshot.result is not None:
                assert snapshot.batch_id == batch_id
        result = await downloader.wait(batch_id)
        return status, members, result


if __name__ == "__main__":
    from examples.offline_components import Accounts, Catalog, Config, Details, Downloads, Login, OfflineEngine

    status, members, result = asyncio.run(
        run(OfflineEngine(), accounts=Accounts, config=Config, login=Login, search=Catalog, details=Details, download=Downloads)
    )
    assert status.warnings and members.quota_known and result.summary.skipped == 1
