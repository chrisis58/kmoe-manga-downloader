# 移除后台下载与日志查询

## REMOVED Requirements

### Requirement: 后台启动

**Reason**: CLI 恢复为一次命令一个生命周期，移除独立后台进程。

**Migration**: 使用 CLI 前台下载。需要在同一 Python 进程中继续执行其他操作时，由调用方持有引擎并保存批次标识。

### Requirement: 读取任务

**Reason**: 旧 progress 命令及后台日志读取协议随后台进程移除。

**Migration**: 通过持有批次的引擎读取保留期内的批次和卷状态。旧任务标识与日志不导入，无法从另一次 CLI 命令查询。

### Requirement: 任务最终结果

**Reason**: 后台进程最终报告随进程管理移除。

**Migration**: 读取批次终态、首个失败原因和各卷汇总。升级前用原版本核对仍在进行的后台任务。

### Requirement: 等待查询

**Reason**: 不再提供针对后台日志的限时等待入口。

**Migration**: CLI 在本次命令中等待本批次。独立调用方可通过同一引擎等待或查询，停止等待不取消批次。
