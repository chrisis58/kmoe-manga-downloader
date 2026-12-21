# 后台下载与进度查询

## Purpose

用户可以提交后台下载并通过任务 ID 查询各卷进度。提交成功只表示任务已经启动，最终结果需另行查询。

## Requirements

### Requirement: 后台启动

`download -b` 或 `--background` SHALL 按指定的下载参数在后台执行，启动后立即返回。后台任务始终适用 [CLI 非交互规则](../cli/spec.md#requirement-交互条件)，即使从可交互终端启动也一样。

#### Scenario: 创建任务

- **WHEN** 后台任务启动成功
- **THEN** 返回任务 ID 和进程 ID，`toolcall` 对应字段为 `task_id` 和 `pid`，无需等待下载结束

### Requirement: 读取任务

`progress <task_id>` SHALL 返回每卷最近一次报告的进度，并根据任务的最终结果判断完成状态。

#### Scenario: 任务不存在

- **WHEN** 找不到该任务的本地记录
- **THEN** 报告错误 45

#### Scenario: 尚无最终结果

- **WHEN** 任务已有进度但未报告最终结果
- **THEN** `toolcall` 返回 `is_finished=false` 和按卷名索引的 `volumes`，同卷只保留最新状态

#### Scenario: 任务完成

- **WHEN** 任务返回成功的下载汇总
- **THEN** `toolcall` 返回 `is_finished=true`、`volumes` 以及[下载汇总字段](../download/spec.md#requirement-卷级汇总)

#### Scenario: 任务失败

- **WHEN** 任务返回非零业务码
- **THEN** 查询报告任务失败，`toolcall` 的业务码为 10，`msg` 保留原错误码和错误说明

### Requirement: 等待查询

`progress --wait` SHALL 接受 0 到 60 的整数秒，默认 0 表示立即查询。

#### Scenario: 等待终态

- **WHEN** 指定正数等待时间
- **THEN** 发现最终结果时立即返回，等待结束仍未完成时返回最近进度
