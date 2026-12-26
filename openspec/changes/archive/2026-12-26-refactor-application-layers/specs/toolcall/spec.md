# 移除旧工具调用输出

## REMOVED Requirements

### Requirement: 结果与进度分流

**Reason**: 移除 toolcall 模式及逐行 NDJSON 输出。

**Migration**: 使用终端展示，或从同一 Python 进程中的引擎读取只读结果和进度。本阶段无等价的 NDJSON 入口，依赖该协议的脚本暂留旧版。

### Requirement: 结果字段

**Reason**: 旧进程结束时输出的统一结果行不再存在。

**Migration**: 按公开结果、业务异常及批次终态区分调用结果与下载结果。

### Requirement: 搜索结果

**Reason**: 专用搜索结果行和字段裁剪协议移除。

**Migration**: 使用 CLI 搜索或从引擎目录查询结果读取书目及分页。

### Requirement: 配置查询结果

**Reason**: 移除机器可读的配置查询结果行。

**Migration**: 通过 CLI 查看配置，或调用引擎的配置查询接口。

### Requirement: 凭证池查询结果

**Reason**: 移除机器可读的凭证池管理输出。

**Migration**: 使用 CLI 管理账号，或读取引擎的脱敏账号视图和计划估算。

### Requirement: 预览结果

**Reason**: 旧预览字段约定随输出模式移除。

**Migration**: 通过 CLI 预览或读取计划视图，区分未知余额和零余额。

### Requirement: 下载批次结果

**Reason**: 下载汇总不再依赖进程退出时的结果行。

**Migration**: 从前台下载汇总或批次结果读取完整统计，区分失败和取消。

### Requirement: 后台提交结果

**Reason**: 移除旧后台进程及进程标识。

**Migration**: 使用前台下载，或在持有引擎的进程内提交并取得批次标识。

### Requirement: 后台查询结果

**Reason**: 移除旧日志的完成标记、错误包装与卷名归集。

**Migration**: 使用原引擎的批次和卷任务标识查询结果。历史后台日志仍由原版本处理。

### Requirement: 敏感字段

**Reason**: 移除旧输出专用的字段替换格式。

**Migration**: 使用引擎的公开视图和脱敏错误，调用方不得依赖旧占位值。

### Requirement: 参数帮助输出

**Reason**: 移除 JSON 格式的参数帮助。

**Migration**: 通过 CLI 查看帮助，Python 调用方查看公开接口说明。

### Requirement: 参数解析失败

**Reason**: 移除标准错误上的 JSON 参数错误协议。

**Migration**: CLI 使用终端错误和退出状态，独立调用方按业务错误处理无效输入。
