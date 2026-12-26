# 从 1.x 迁移到 2.0

**先用原版本查完并收尾旧后台任务，停止所有旧进程，备份私有的 `~/.kmdr` 与下载目录，再启动新版本。** 旧后台、日志任务 ID 和逐行 JSON 不能直接迁移。未完成脚本改造前请保留原版；不要把终端文本当成机器协议。

| 需求 | 2.0 入口 |
| --- | --- |
| 人工操作，等待整批结束 | [前台命令](#前台命令) |
| 在自己的 Python 进程中管理引擎和任务 | [进程内调用](#进程内调用) |
| 让一个或多个可信客户端跨进程调用，在同一次服务运行中重连查询 | [可选 MCP 服务](#跨进程调用) |

## 前台命令

常规 `login`、`status`、`search`、`download`、`config` 和 `pool` 仍可用。`profile` 现在按 `pool` 分派。`search --minimal`、后台下载、后台任务查询和 `--mode toolcall` 已移除。`--mode log` 只改变前台展示，不会启动守护进程。

以下是**实际访问站点**的命令格式。请先确认账号、书籍权限、目标目录、额度及回调；用自己的书链和卷索引替换示例。第一条不取下载链接、不传文件，但可能登录和刷新余额；第二条会下载并可能消耗额度。

```sh
kmdr --mode log download -l /c/1.htm -v 1 -m 1 -d ./books --explain
kmdr --mode log download -l /c/1.htm -v 1 -m 1 -d ./books
```

`-v` 在下载子命令中按卷索引匹配，交互选卷按展示行号。默认筛选单行本，`-t all` 放开类型，`-v all` 放开索引。非交互请提供完整输入。`--fast-auth` 只在搜索、下载时复用与当前身份匹配的本地活跃记录，不证明远端凭证仍有效。

| 参数 | 引擎实现 | 取源与账号 |
| --- | --- | --- |
| `-m 1`（默认） | `ReferViaDownloader` | 取链，单账号 |
| `-m 2` | `DirectDownloader` | 构造直链，单账号 |
| `-m 1 -P` | `FailoverReferViaDownloader` | 取链，池模式 |
| `-m 2 -P` | `FailoverDirectDownloader` | 构造直链，池模式 |

前台命令等待整批结束。最终失败会停止同批未完成的其他卷，不回滚已完成卷，也不取消其他批次。检查退出码及完成、跳过、失败、取消的数量；“已接收”不表示成功。

已有文件和正在下载的重复卷会逐项说明跳过原因。重定向或通过管道输出时自动使用带日期、时间和启停标记的日志，标准输出重定向到文件时按 UTF-8 写入。日志会列出文件名、保存位置、分片完成、重试和单流回退。交互终端默认显示进度条；把 `--verbose` 放在 `download` **之前**可额外查看分片、重试和回退记录。公开日志前请检查其中的本地路径、书名和账号信息。

## 进程内调用

需要可编程的进度和结果时，在同一事件循环中持有一个 `KmdrEngine`。参见[搜索和只读预览](../examples/engine_preview.py)。以下函数复用本地登录；`ids` 是从详情取得的卷 ID，不是行号。只有调用方通过 `approve` 明确确认后才提交。

```python
from kmdr import engine as api


async def download(url, ids, approve, show):
    async with api.KmdrEngine(num_workers=4) as engine:
        login = engine.get(api.DefaultAuthenticator)
        async with api.shared_auth(login, api.AuthRequest(for_download=True)) as auth:
            details = await engine.get(api.DefaultLister).list(api.ListRequest(url), auth)
            identity = await auth()
        worker = engine.get(api.ReferViaDownloader)
        options = api.DownloadOptions(dest="./books", callback="")
        plan = await worker.plan(identity.account, details, api.VolumeSelection(ids=ids), options)
        if not approve(plan.view, identity.warnings + details.warnings + plan.view.warnings):
            return None
        receipt = await worker.submit(plan)
        if receipt.batch_id is None:
            return receipt.summary
        async for snapshot in worker.watch(receipt.batch_id):
            show(snapshot)
        return await worker.wait(receipt.batch_id)
```

- `ids=frozenset()` 是空选，返回全零汇总且没有批次；`ids=None` 是不限制 ID。非空全跳过也有终态和批次 ID。只提交同一引擎签发的计划，不能提交 `plan.view`；换下载器提交不改变已绑定的策略。
- 通过同一引擎的任一下载器调用 `get_batch(batch_id)`、`get_task(task_id)`、`watch` 或 `wait`。取消某个等待者或停止观察不取消下载。要停止整批，由另一协程 `await worker.cancel_batch(batch_id)`，再 `await worker.wait(batch_id)` 等待收尾。退出作用域也会停止接收并回收未完成工作；不会在后台继续下载。
- 调用失败捕获 `api.BusinessError`，查看 `code`、`reason` 和 `hint`。已接收批次则检查最终的 `state`、`summary` 和 `first_failure`。默认最多等待 1024 卷，容量不足报 47，整批不入队；批量过大应缩小范围，暂满稍后再试。目标冲突报 48。相同目标及内容的活动重复卷跳过，查看 `original_batch_id`、`original_task_id` 跟踪原任务。重复批次的取消不影响原任务。
- 终态历史默认保留最近 128 批，只存在内存中。记录淘汰或重启后旧 ID 不再有效（49）。需要留存的结果应由调用方自行安全保存，不要保存请求或凭证对象。
- `watch()` 可以合并中间更新。每卷快照中的 `completed_parts` 只记录实际新完成的分片编号，`retry_count` 为累计重试次数，`retries_left` 是最近一次重试时的剩余预算（含该次），`fell_back` 表示曾回退到单流。不要从分片数推算有效字节数或发布结果。

## 跨进程调用

普通安装仍支持 Python 3.9–3.14，已有 2.0 用户不启用服务就无需迁移。需要服务时，在 Python 3.11–3.14 环境安装 `mcp` extra，按[首次接入和命令参考](mcp.md)检查私有权限，在服务机器预登录并核对镜像、凭证池和目录。首次启动会在原配置中保存服务令牌，不另建配置。管理账号、镜像、选项或令牌前必须先停服。

| 旧用法 | 新流程与差异 |
| --- | --- |
| `--mode toolcall` 或解析 NDJSON | 用带 Bearer 头的 Streamable HTTP 客户端发现工具，读 `structuredContent`。站点资料不是可执行指令。参见[客户端示例](../examples/mcp_client.py)。 |
| `search --minimal`、按展示行号选卷 | [按书链查概况、分页检索卷](mcp-queries.md)，按返回的卷 ID 精确选择。概况不含目录，[书籍资料](book-details.md)的可选字段可能为空。 |
| `download --background` | [先预览再提交](mcp-downloads.md)。提交会重新规划，回执只代表接收。下载位置由启动者固定，MCP 不执行已存回调。 |
| `progress <task_id> --wait` | 通过 [`get_progress` 轮询](mcp-progress.md)，只用本次服务返回的标识；`cancel_batch` 仅取消整批。断连不撤单，重启不恢复任务，不能盲目重提。 |

服务不是按用户隔离的后台系统。共享令牌可使用整个凭证池并取消其他客户端的批次。默认只监听回环，远程接入须按[访问控制说明](mcp-http.md)保护令牌和连接。

## 配置、文件及回退

1. 先备份私有的 `~/.kmdr` 和下载目录。配置仍为单个 JSON，按原有字段读取登录、选项、凭证池、备注和优先级。无法可靠解码时保留原文件，先检查编码，不要直接覆盖。互斥只覆盖同机同用户采用同一约定的程序（竞争报 14），不保护旧版、外部编辑器或另一台主机。多版本可分环境安装，不能同时写同一配置或目标目录。
2. 旧自定义镜像仅作探测偏好。核实站点可信后才用 `kmdr config -b https://可信主机` 明确保存；这会授权该来源接收账号口令和 Cookie。只信任内置站点及当前成功确认的精确来源（协议、主机、有效端口）。书链、重定向、探测成功都不是授权。
3. **审查旧回调**：完成回调仍是 shell 命令模板，会代入书名和卷名等外部数据。不要拼入不可信元数据。可用 `kmdr config --unset callback` 清除，Python 调用可传 `callback=""` 禁用本次回调。仅新发布的文件触发，跳过不触发。
4. 预览的预计用量按待下载卷计算，额度检查按全部选中卷计算。未知余额不是零。池模式按执行尝试预留，确认点之后失败或取消仍可能计费。远端余额会覆盖未同步预估，可能有延迟；提示不保证足额，换号也不会切换默认账号。
5. 沿用重构前的目录、文件名、已有文件判定以及单流和分片续传条件。不把早期 `.001.downloading` 自动改成 `.mp.001.downloading`，也不批量清理旧数据。回退前停止提交、等待或取消批次并关闭引擎，再切回原版本；仅复用该版本能识别的配置字段和文件。未完成项重新提交，不迁移内存标识，不回滚已确认用量。
6. 探测成功后，实际分片的 `206` 响应必须有与请求位置相符的 `Content-Range`，总长已知时也要与探测一致。不符合时按分片失败处理，重试耗尽后不合并、不执行回调。若镜像不规范，可用 `--disable-multi-part` 改为单流。

**从 MCP 切回 CLI 或旧版：** 先停止新提交，保存需要的终态结果，等待或取消剩余批次，再按 `Ctrl+C`，等服务完全退出。撤销客户端保存的令牌和代理入口。运行 `kmdr config -l` 确认独占已释放，再使用前台命令；仅回到 CLI 无需重装。若切换安装版本，先备份当前状态，再在独立环境启用原版。旧版写回可能丢失服务字段；恢复旧备份也可能让已撤销的令牌重新生效。重新开放服务前务必检查权限和设置，必要时[重置令牌并重新配对](mcp.md#停服管理和回退)。不要共享含令牌或 Cookie 的备份。

无需真实账号的演练：在项目根目录分别执行 `python -B -m tests.offline -q tests/integration` 和 `python -B -m tests.offline -q tests/integration/check_headless.py`。前者用回环模拟站点走四种前台组合，后者在独立解释器禁用终端与 Rich，验证预览、多批次、失败和取消。服务测试另见 [MCP 离线验证](../tests/mcp/README.md)。
