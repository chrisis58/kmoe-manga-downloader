# 工具调用输出

## Purpose

`--mode toolcall` 供外部调用方读取结构化进度和结果。调用方需要区分命令的业务结果、参数解析响应以及进程退出码。

## Requirements

### Requirement: 结果与进度分流

`toolcall` SHALL 抑制常规终端展示，通过标准输出逐行发送 JSON（NDJSON）。进度即时输出，有业务结果时仅输出最终结果。

#### Scenario: 搜索完成

- **WHEN** 搜索成功
- **THEN** 输出搜索结果，不单独输出认证结果

#### Scenario: 多卷下载

- **WHEN** 下载报告 `downloading`、`completed`、`failed` 或 `skipped`
- **THEN** 输出 `type=progress`，包含 `volume`、`size_mb`、`status` 和可用的 `percentage`
- **AND** 下载结束后输出[批次汇总](../download/spec.md#requirement-卷级汇总)

### Requirement: 结果字段

业务结果 SHALL 包含 `type=result`、数值 `code`、消息 `msg` 和数据 `data`。各命令的业务规格定义成功时的 `data` 内容和具体业务错误码。

#### Scenario: 正常结果

- **WHEN** 命令成功并返回业务数据
- **THEN** `code=0`，`msg=success`，`data` 为结果内容

#### Scenario: 命令执行失败

- **WHEN** 命令报告业务错误或未分类异常
- **THEN** 返回相应的业务码，未分类异常使用 50，`msg` 说明原因，`data` 为 `null`

#### Scenario: 区分业务码与退出码

- **WHEN** 查询[不存在的后台任务](../background-download/spec.md#requirement-读取任务)
- **THEN** 最终结果保留任务查询的非零业务码，进程退出码仍为 0

### Requirement: 敏感字段

工具结果 SHALL 隐藏凭证中的敏感字段。

#### Scenario: 返回账号凭证

- **WHEN** 返回单个凭证或凭证列表
- **THEN** 将 `cookies` 替换为 `***SENSITIVE***`，保留用户名和额度等非敏感信息

### Requirement: 参数帮助与解析失败

使用 `--mode toolcall` 时，参数帮助与解析错误 SHALL 通过专用 JSON 响应返回。

#### Scenario: 请求帮助

- **WHEN** 执行 `kmdr --mode toolcall download --help`
- **THEN** 标准输出返回 `code=0`、`msg=usage_info` 和参数描述，进程退出码为 0

#### Scenario: 参数校验失败

- **WHEN** 执行 `kmdr --mode toolcall download --method 3`
- **THEN** 标准错误输出返回 `code=13`、错误说明和空 `data`，不带业务结果的 `type` 字段，进程退出码为 1
