# 2.0 结果判读、MCP 与进程内调用

CLI 只有供人阅读的交互和日志展示，没有稳定的机器输出格式。不要依赖颜色、换行、进度频率或固定文案。用户拒绝继续、只做预览或选中零卷都可能正常退出；不能只看退出状态就宣布文件已下载。

## MCP 结构化结果

对[个人服务](../assets/examples/mcp.md)使用 SDK，先区分 HTTP 拒绝、JSON-RPC 协议错误和实际工具结果。工具返回 `structuredContent`（Python SDK 为 `structured_content`），兼容文本是同一投影的 JSON，不必解析文本。

- `isError=true`：`data=null`，检查 `error.code`、`reason`、`hint` 和 `diagnostic`。`warnings` 里可能还有同次操作的警告。
- `isError=false`：`error=null`，仍须查看 `warnings` 中各项的 `code` 与 `message`。`submit_download` 返回的是接收快照，`get_progress` 成功也可能查到失败终态。以 `data.state`、`data.summary` 和 `data.result` 判断实际执行结果。
- 服务不会向工具交付可复用计划。使用相同参数独立预览和提交，不要把下文的进程内对象作为工具参数。

## Python 公开契约

应用从 `kmdr.engine` 导入类型，用 `async with KmdrEngine() as engine` 持有作用域，通过同步的 `engine.get(具体类)` 取得组件。相同引擎按具体类复用实例；不获取内部会话、凭证、配额对象或调度器。

| 业务 | 具体类示例 | 主要操作与结果 |
| --- | --- | --- |
| 配置 | `DefaultConfigurer` | `read()` 返回 `ConfigView`；代理展示值不能作为实际连接参数回填。修改须走对应业务操作。 |
| 账号 | `DefaultAccountManager` | `status(StatusRequest())` 自行在线验证一次。`list` 和 `refresh` 返回 `AccountListResult`，含活跃账号合计、逐账号警告及列表警告。 |
| 认证 | `DefaultAuthenticator` | `authenticate(AuthRequest(...))` 返回 `AuthResult`。用 `account` 引用本次身份，区分在线、缓存和仅本次下载可用的降级验证。 |
| 目录 | `DefaultCataloger` | `catalog(CatalogRequest(...), auth)` 返回 `CatalogPage`。合法空页不是查询失败。 |
| 详情 | `DefaultLister` | `list(ListRequest(...), auth)` 返回 `BookDetails`。同一次操作可用 `shared_auth` 共享认证，结束后不再调用该提供者。 |
| 下载 | `ReferViaDownloader`、`DirectDownloader` 或对应的 `FailoverReferViaDownloader`、`FailoverDirectDownloader` | `plan` 复用已有详情和明确的 `VolumeSelection`，绑定策略与选项；`submit` 接收本引擎签发的原计划，不接受预览视图。 |

## 示例：在已持有的引擎中查询和预览

以下仅定义函数，不创建引擎或发起请求。由调用方在取得用户授权后传入当前引擎、经过核对的书页链接、明确的卷 ID 集合和保存目录。该操作可能联网、更新登录或余额，但不会提交下载。

```python
from kmdr import engine as api


async def preview(engine, url, volume_ids, dest):
    login = engine.get(api.DefaultAuthenticator)
    lister = engine.get(api.DefaultLister)
    async with api.shared_auth(login, api.AuthRequest(for_download=True)) as auth:
        details = await lister.list(api.ListRequest(url), auth)
        result = await auth()
    downloader = engine.get(api.ReferViaDownloader)
    choice = api.VolumeSelection(ids=frozenset(volume_ids))
    plan = await downloader.plan(result.account, details, choice, api.DownloadOptions(dest=dest))
    warnings = result.warnings + result.view.warnings + details.warnings + plan.view.warnings
    return plan, warnings
```

向用户说明 `plan.view.pending`、`skipped`、`estimate_mb` 和 `check`。估算仅针对缺失卷，下载前检查针对全部选中卷；`available_mb is None` 是未知而非零。警告与成功可同时出现，保存失败不代表本次业务失败。若用户决定结束，不提交即可。

## 确认后的批次

1. 仅经确认后，才在同一作用域执行 `receipt = await downloader.submit(plan)`。若 `receipt.batch_id is None`，这是空选择，直接读取零汇总。全跳过的非空批次也有标识。
2. 标识表示已接收，不表示已完成。用 `get_batch`、`get_task` 查询，或 `async for snapshot in downloader.watch(batch_id)` 观察只读快照。终止观察或取消单次等待不等于取消下载；主动停止需 `await downloader.cancel_batch(batch_id)` 并等待收尾。
3. 用 `final = await downloader.wait(batch_id)` 取得终态，读取 `state`、`summary`、`volumes` 和 `first_failure`。卷最终失败会取消同批未结束卷，其他批次不受影响。回调失败只产生警告。活动重复项的跳过不证明原任务已成功。
4. 业务调用失败抛 `BusinessError`，取消单独传播；已接收批次的失败是正常返回的失败终态。标识只在本引擎保留期内有效，历史淘汰或关闭后不能用于恢复任务。

参见[错误处理](error-codes.md)和[终端前台示例](../assets/examples/foreground.md)。
