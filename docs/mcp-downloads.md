# MCP 下载：从预览到接收回执

先按[监听与访问控制](mcp-http.md)连接，再用[书内卷检索](mcp-queries.md)确认卷 ID。以下为虚构书籍的 `tools/call` 参数。读取结果的 `structuredContent`：`error` 为 `null` 时检查 `data` 和 `warnings`。工具调用成功不等于文件已经下载成功。

## 1. 先看计划

```json
{"name":"plan_download","arguments":{"book_url":"/c/A.htm","volume_ids":["01","02"]}}
```

假设两卷标称大小分别为 2 MB 和 3 MB，第一卷已存在，账号余额为 4 MB。预览的 `data` **节选**如下：

```json
{
  "target_dir":"测试书",
  "summary":{"selected":2,"pending":1,"skipped":1},
  "estimate_mb":3,
  "check":{"required_mb":5,"available_mb":4,"quota_known":true,"insufficient":true}
}
```

`estimate_mb` 只计算待下载卷，`check` 按全部选中卷检查额度，因此两项结论可以不同。`selected`、`pending` 和 `skipped` 列出相应的卷资料。预览可能刷新账号信息，但不预留名额、不取下载链接、不传输文件，也不返回批次 ID。

## 2. 用户确认后提交

向用户说明选卷、服务器相对目录、预估用量及警告，获得明确确认后才调用：

```json
{"name":"submit_download","arguments":{"book_url":"/c/A.htm","volume_ids":["01","02"]}}
```

提交不接受预览对象或估算；它会重新获取详情并检查文件、额度和队列。余额不足只是预检警告，服务不会再次询问。如果第一卷仍存在、第二卷被接收，回执的 `data` **节选**可能是：

```json
{
  "batch_id":"example-batch",
  "state":"queued",
  "target_dir":"测试书",
  "summary":{"selected":2,"completed":0,"skipped":1,"failed":0,"cancelled":0}
}
```

`tasks` 包含本批次新接收的卷任务和 `task_id`；此时 `completed` 为零。文件留在服务机器，`target_dir` 相对本次服务固定的下载根。保存返回的原样 ID，通过 `get_progress` 查询最终结果，不解析 ID 或按传输字节推定成功。

### 两个工具共用的输入

- `book_url` 为书链；`volume_ids` 和 `filters` 必须二选一。卷 ID 是字符串，保留前导零。全选要显式写 `"filters":{"type":"all"}`，不能省略选择或传空对象。还可用 `type`（`volume`、`extra`、`serialized`）、`indices`（站点索引）、`max_size_mb` 和 `limit` 筛选。
- `format` 可选 `epub` 或 `mobi`，省略沿用服务端配置及默认值。`method` 默认 `refer`，也可用 `direct`。`multipart` 可选 `auto`（默认）、`try` 或 `disable`。`vip` 默认 `false`，启用也不保证取得 VIP 链接。
- `use_pool` 默认 `false`；设为 `true` 可使用服务端整个凭证池，可能消耗其他账号的额度。不能指定账号、凭据、路径、代理、重试次数、并发或回调。MCP 始终禁用完成回调，若本机配置过模板，两次调用均返回 `CALLBACK_DISABLED` 警告，不更改 CLI 配置。

## 3. 判断是否需要跟进

| 情况 | 提交结果与下一步 |
| --- | --- |
| `volume_ids: []` 或合法筛选未命中 | 成功且汇总全零，`batch_id`、`state` 均为 `null`；没有任务要查询。 |
| 非空选择全部已有 | 有新批次，`state` 为 `succeeded`，`tasks` 为空；`skipped` 每项的 `skip_reason` 为 `exists`。这不代表本次新下载了文件。 |
| 相同目标仍在执行或排队 | 重复项为 `duplicate`。用该项的 `original_batch_id` 或 `original_task_id` 跟进原工作。新批次不接管原任务，取消新批次也不会取消原任务。原工作结束后不保证重复提交幂等，断连不应盲目重提。 |
| 准备失败或拒绝接收 | `isError=true`、`data=null`，本次没有占位批次或部分接收。按 `error.code`、`hint` 处理，不把 HTTP 成功当作已接收。 |

例如 `error` 中的 `code: 47` 表示等待队列容量不足。`required` 和 `available` 是**任务数**而非 MB，已存在和活动重复的卷不占用新名额：

- `kind: "BATCH_TOO_LARGE"`，例如需要 2、可用 1 且队列上限也是 1：缩小选卷范围，等待不能解决单批过大。
- `kind: "TEMPORARILY_FULL"`，例如需要 1、可用 0：待队列腾出名额后重新核对并提交。
- `code: 48` 是不同内容争用同一目标文件。核对冲突卷，必要时由服务管理者处理；不要向工具传入替代路径。
