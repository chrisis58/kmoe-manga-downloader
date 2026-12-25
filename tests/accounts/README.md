# 账号刷新、授权与配额回归

在仓库根目录运行，隔离入口只使用当前源码、虚构配置、受控站点与本地回环服务：

```text
python -B -m tests.offline -q tests/accounts tests/lifecycle/test_refresh_shutdown.py tests/lifecycle/test_download_binding.py tests/planning tests/download_execution
```

- `test_refresh.py` 和 `test_revocation.py`：验证等价请求共享与不同验证条件的重判；控制口令、Cookie、资料轮换、撤销和等待者恢复顺序。连接代理明确返回 403/407 时，预检不能以暂时故障降级。公开管理操作与刷新冲突时先断言忙碌，再从内部合并点注入新代次，保留旧回复和同值换代的反例。
- `test_allocation.py`：用可控时钟验证远端更新时间与本地结算独立；旧配置的 `update_at` 只代表远端同步。刷新成功清除旧预估，但保留尚未结算的预留。100 MB 余额减 20 MB 预留后只能再分配 80 MB，原预留确认后不重复记账。另验只读授权的余额、身份收敛、候选、预览内换代和成员移除后的撤销。
- `test_conflicts.py`：阻塞实际写入或资料响应，分别从管理侧与更新侧发起冲突。区别业务码 24 与配置独占码 14；检查取消、异常、关闭、重试和重启。Python 3.9 的队列和事件在运行中的循环内创建。
- `tests/download_execution`：由真实执行路径发出用量确认和失效通知，覆盖多卷同账号、无效后换号、重启和取消收尾。

本轮 Windows 的 CPython 3.9.25 和 3.13.15 由协调方在上述隔离入口分组执行。共享刷新、冲突矩阵、时钟与候选、单卷执行及跨批结算均通过；后补的临时授权结算、同凭证收敛后的预留、预览刷新轮换及移除成员后的失效通知，也已在两版当前源码的联合回归中通过。各组测试可能重叠，不相加。未访问真实站点、用户配置或凭证。
