# 单卷执行离线验证

从仓库根目录运行当前源码，测试仅使用临时配置、虚构身份、内存响应和回环站点。回调以替身验证模板与调用次数，不运行外部命令。

```console
python -B -m tests.offline -q tests/download_execution tests/transfer tests/progress/test_transfer.py
```

| 具体组件 | 策略 | 使用凭证池 | 执行时委托 |
| --- | --- | --- | --- |
| `ReferViaDownloader` | `refer` | 否 | 无 |
| `DirectDownloader` | `direct` | 否 | 无 |
| `FailoverReferViaDownloader` | `refer` | 是 | 同引擎 `ReferViaDownloader` |
| `FailoverDirectDownloader` | `direct` | 是 | 同引擎 `DirectDownloader` |

`FailoverDownloader` 是内部抽象基类，不能请求实例。每次换号都重新获取来源，只有池模式建立预留。Refer 在取链 HTTP 状态检查成功后、读取正文前确认；Direct 在探测或单流的首次成功文件响应确认。单流回退和分片重试沿用同一来源和确认点。确认仅用于本地估算，不证明远端扣费。

扩展取源方式时，在 `_downloads` 内实现 `SingleDownloader._source`，返回 `FileSource` 声明能否续传、是否需要站点身份及文件响应确认点。凭证默认不发送，授权与重定向复核仍由公共执行路径处理。需要池模式时用 `FailoverDownloader` 子类指定 `delegate`。两个具体类都须标记 `@component`，可直接传给 `engine.get`；只有需要暴露给 CLI 时才加入前端注册表。不要用展示名分派行为。

- `test_strategies.py`：四类共用契约，身份与格式、失效换号、余额高估、拒绝与解析失败、取消及重启。另用未注册到 CLI 的自定义策略验证跨实现提交、身份、续传和一次结算。
- `test_batches.py`：不同批次共享请求上限、单账号并发比例、跨远端刷新结算，分片失败与收尾。
- `test_cancellation.py`：阻塞实际写入、合并、重命名及回调；交错主动取消、同批失败、重复提交及引擎退出。
- `test_revoked_attempt.py`：等候请求名额后复核授权，已撤销的凭证或镜像不得继续接收身份。保存失败单独报告，不覆盖下载结果。
- `../transfer` 和 `../progress/test_transfer.py`：旧文件字节样本、文件请求来源限制与重定向、传输重试、有效进度及断点保留。
