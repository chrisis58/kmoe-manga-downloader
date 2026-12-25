# 前台下载与等待示例

下面的书链只作语法示例。`--explain` 会查询书籍和可能需要的账号资料，不会提交批次。去掉它才会实际下载；`-m` 可取 1（Refer）或 2（Direct），`-P` 独立控制是否使用凭证池。

```text
kmdr download -l https://example.invalid/c/1.htm -v 1-3 --explain
kmdr download -l https://example.invalid/c/1.htm -v 1-3 -m 2 --explain
kmdr download -l https://example.invalid/c/1.htm -v 1-3 -P --explain
kmdr download -l https://example.invalid/c/1.htm -v 1-3 -m 2 -P --explain
```

在同一引擎作用域内，已选定的 `downloader` 生成 `plan` 后可以直接等待，也可以先观察。下面的函数只提交一次，不会把“已接收”当作成功。停止展示不会取消下载；命令被中断时，前端会另行 `cancel_batch()` 并 `wait()` 收尾。

```python
async def submit_and_wait(downloader, plan, display=None):
    receipt = await downloader.submit(plan)
    if receipt.batch_id is None:
        return receipt.summary, None
    if display is not None:
        async for snapshot in downloader.watch(receipt.batch_id):
            display(snapshot)
    final = await downloader.wait(receipt.batch_id)
    return final.summary, final.first_failure
```

离线回归：`python -B -m tests.offline -q tests/cli tests/terminal`。使用内存终端、公开契约替身、虚构凭证及隔离目录内的已有文件，不需要真实账号。
