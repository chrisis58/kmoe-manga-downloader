# 工具调用输出

## Purpose

调用方需要在无人值守时读取进度、判定操作结果并保护凭证。本规格记录现有 NDJSON 协议的判定规则，字段示例见[输出格式](../../../skill/kmdr/references/output-format.md)。

## Requirements

### Requirement: 结果与进度分流

工具调用 SHALL 抑制常规终端展示，通过标准输出逐行提供 JSON。进度（`type=progress`）即时发送，有业务结果时只输出所请求操作的最终结果（`type=result`）。

#### Scenario: 含前置步骤的操作

- **WHEN** 搜索或下载包含认证步骤
- **THEN** 不单独输出认证结果，下载期间可按卷报告进度

### Requirement: 结果字段

工具调用 SHALL 以业务码 `code` 表示操作结果。零表示成功，`data` 提供业务数据。非零表示失败，`msg` 说明原因，`data` 为空。未分类异常使用错误码 50。

#### Scenario: 业务失败但进程正常退出

- **WHEN** 查询[不存在的后台任务](../background-download/spec.md#requirement-读取任务)
- **THEN** 即使进程退出码为零，最终结果仍保留非零业务码

### Requirement: 查询结果

工具调用 SHALL 保留查询结果的业务含义，包括分页、已保存的选项和镜像、账号列表及可用总额度。

#### Scenario: 精简搜索结果

- **WHEN** 调用方只请求书名和链接
- **THEN** 仅精简每本书的信息，保留页码、页数和本页数量

#### Scenario: 凭证池为空

- **WHEN** 查询的凭证池尚无账号
- **THEN** 结果数据为先添加账号的说明

### Requirement: 下载结果

工具调用 SHALL 区分[预览计划](../download/spec.md#requirement-预览计划)与[批次汇总](../download/spec.md#requirement-卷级汇总)。预览提供绝对目标目录、格式、卷清单和额度估算。批次结果按已报告的卷状态汇总。

#### Scenario: 可用余额未知

- **WHEN** 预览可估算下载用量但无法确定余额
- **THEN** 保留预计用量，可用余额 `avai_quota_mb` 为 `null`，避免误报为零

#### Scenario: 空选择或部分失败

- **WHEN** 没有选中卷或部分卷失败
- **THEN** 空选择返回全零汇总，即使请求了预览。部分失败时批次成功码不能证明全部卷已完成

### Requirement: 后台任务结果

工具调用 SHALL 区分[任务提交和执行结果](../background-download/spec.md)，使调用方能据此决定是否继续查询。

#### Scenario: 提交与跟踪

- **WHEN** 任务已成功启动
- **THEN** 返回任务和进程标识。后续查询提供完成标记 `is_finished` 和按卷名归集的最新进度，成功完成时附带批次汇总

#### Scenario: 后台任务失败

- **WHEN** 任务自身返回失败结果
- **THEN** 查询报告错误 10，错误说明保留原始任务错误码和原因

### Requirement: 敏感字段

工具结果 SHALL 对凭证中的敏感信息脱敏。

#### Scenario: 返回账号凭证

- **WHEN** 返回单个凭证或凭证列表
- **THEN** 将 Cookie 替换为 `***SENSITIVE***`，保留用户名和额度等非敏感信息

### Requirement: 参数帮助与解析失败

工具调用 SHALL 使调用方能够在业务执行前识别帮助信息和参数错误。

#### Scenario: 请求帮助或提交无效参数

- **WHEN** 参数解析阶段直接返回响应
- **THEN** 帮助以 JSON 写入标准输出并正常退出。参数错误以 JSON 写入标准错误，返回错误码 13 和非零进程退出码
