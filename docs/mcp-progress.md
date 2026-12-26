# MCP 下载进度与整批取消

从[提交回执](mcp-downloads.md)保存 `batch_id` 和 `tasks` 中所需的 `task_id`，把它们当作不透明字符串。空选的 `batch_id` 为 `null`，无需查询。以下为 `tools/call` 参数，示例 ID 使用时换成回执中的原值。

## 轮询批次或单卷

```json
{"name":"get_progress","arguments":{"batch_id":"example-batch"}}
```

```json
{"name":"get_progress","arguments":{"task_id":"example-task"}}
```

每次只能传一个标识。批次快照含分类汇总 `summary`、跳过项 `skipped` 和任务列表 `tasks`。查看单卷时，`phase` 表示当前阶段，`total_bytes` 可能为 `null`；即使字节已传完，也可能还在合并或发布。以批次的 `state` 和最终 `result` 为准。

例如，已通过[访问校验](mcp-http.md)的 Python SDK 客户端可以每两秒查询一次，最多查询 30 次。停止轮询或断开客户端**不会取消已接收的批次**。

```python
import asyncio


async def poll_batch(client, batch_id):
    for attempt in range(30):
        if attempt:
            await asyncio.sleep(2)
        reply = await client.call_tool("get_progress", {"batch_id": batch_id})
        payload = reply.structured_content
        if reply.is_error:
            raise RuntimeError(payload["error"]["code"], payload["error"]["hint"])
        batch = payload["data"]
        if batch["state"] in {"succeeded", "failed", "cancelled"}:
            return batch
    return None  # 观察窗口结束，稍后可用原标识继续查询。
```

`isError=false` 只说明查询成功。若批次为 `failed`，查看 `result.first_failure` 和 `result.volumes`；`cancelled_by_failure` 表示该卷因同批失败而被取消。不要因此自动重提。

## 请求取消后继续观察

先确认用户要取消的**整个批次**，再调用：

```json
{"name":"cancel_batch","arguments":{"batch_id":"example-batch"}}
```

- 返回 `stopping` 表示已受理，仍可能有卷在收尾；继续轮询原批次。返回终态时无需再等，重复取消保留中的终态批次会得到原结果。
- 取消只影响本批次拥有的未结束任务。`duplicate` 项仍归 `original_batch_id`，可用 `original_task_id` 跟进原卷；其他批次不受影响。不能用 `task_id` 单独取消某一卷，也不要截取或改写标识。
- 任一持有有效服务令牌的客户端均可查询或取消，无需重新登录站点。传入未声明的参数返回 41；把卷任务 ID 当作批次 ID，或记录未知、已淘汰、服务已重启，返回 49。记录只在本次服务中有限保留，及时保存需要的终态结果。
