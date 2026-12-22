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

### Requirement: 搜索结果

工具调用 SHALL 在[搜索结果](../catalog/spec.md#requirement-搜索分页)中保留分页信息。

#### Scenario: 精简搜索结果

- **WHEN** 调用方只请求书名和链接
- **THEN** 仅精简每本书的信息，保留页码、页数和本页数量

### Requirement: 配置查询结果

工具调用 SHALL 分别返回已保存的下载选项和镜像地址。

#### Scenario: 查询已保存的配置

- **WHEN** 用户已保存下载选项和站点镜像
- **THEN** 查询结果同时包含两项内容

### Requirement: 凭证池查询结果

工具调用 SHALL 在凭证池非空时返回账号列表和[可用总额度](../credential-pool/spec.md#requirement-汇总可用余额)。

#### Scenario: 凭证池为空

- **WHEN** 查询的凭证池尚无账号
- **THEN** 结果数据为先添加账号的说明

### Requirement: 预览结果

请求预览且已选中卷时，工具调用 SHALL 返回[预览计划](../download/spec.md#requirement-预览计划)，包含绝对目标目录、格式、卷清单和额度估算。

#### Scenario: 可用余额未知

- **WHEN** 预览可估算下载用量但无法确定余额
- **THEN** 保留预计用量，可用余额 `avai_quota_mb` 为 `null`，避免误报为零

### Requirement: 下载批次结果

工具调用 SHALL 按已报告的卷状态返回[批次汇总](../download/spec.md#requirement-卷级汇总)。

#### Scenario: 空选择

- **WHEN** 没有选中任何卷
- **THEN** 返回全零汇总，即使请求了预览

#### Scenario: 部分卷失败

- **WHEN** 批次返回成功码但部分卷报告失败
- **THEN** 汇总保留失败卷数，成功码不足以判定全部卷已完成

### Requirement: 后台提交结果

工具调用 SHALL 为已启动的[后台任务](../background-download/spec.md#requirement-后台启动)提供后续查询所需的标识。

#### Scenario: 提交成功

- **WHEN** 任务已成功启动
- **THEN** 返回任务和进程标识，执行结果通过后续查询获取

### Requirement: 后台查询结果

工具调用 SHALL 通过完成标记 `is_finished` 区分仍需跟踪的任务和已成功完成的任务。

#### Scenario: 跟踪任务

- **WHEN** 查询尚在执行或已成功完成的任务
- **THEN** 按卷名归集最新进度，成功完成时附带批次汇总

#### Scenario: 后台任务失败

- **WHEN** 任务自身返回失败结果
- **THEN** 查询报告错误 10，错误说明保留原始任务错误码和原因

### Requirement: 敏感字段

工具结果 SHALL 对凭证中的敏感信息脱敏。

#### Scenario: 返回账号凭证

- **WHEN** 返回单个凭证或凭证列表
- **THEN** 将 Cookie 替换为 `***SENSITIVE***`，保留用户名和额度等非敏感信息

### Requirement: 参数帮助输出

工具调用 SHALL 在业务执行前以 JSON 返回请求的参数帮助。

#### Scenario: 请求帮助

- **WHEN** 参数解析阶段响应帮助请求
- **THEN** 将帮助写入标准输出并正常退出

### Requirement: 参数解析失败

工具调用 SHALL 使调用方能在业务执行前识别参数错误。

#### Scenario: 提交无效参数

- **WHEN** 参数解析阶段拒绝输入
- **THEN** 以 JSON 将错误写入标准错误，返回错误码 13 和非零进程退出码
