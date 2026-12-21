# 命令行与调用流程

## Purpose

一次 kmdr 调用执行一项命令。这里约定命令和参数的含义、何时可以要求用户输入，以及开始下载前需要满足的条件。

## Requirements

### Requirement: 命令入口

命令行 SHALL 按子命令执行操作，默认使用 `interactive` 模式，可用全局 `--mode` 切换到 `log` 或 [`toolcall`](../toolcall/spec.md)。

#### Scenario: 查看帮助

- **WHEN** 未指定子命令
- **THEN** 显示帮助

#### Scenario: 本地操作

- **WHEN** 未连接站点或未登录
- **THEN** 仍可用 `version` 查看版本、用 `config` 管理配置或用 `progress` 查询本地任务

#### Scenario: 同名参数

- **WHEN** 用户在不同位置指定 `-v`
- **THEN** 全局 `-v` 开启详细输出，`download -v` 指定选卷表达式

### Requirement: 交互条件

CLI 的所有命令 SHALL 仅在 `interactive` 模式且终端支持交互时请求用户输入。在 `log`、`toolcall` 模式或不支持交互的终端中，均不得提示或等待用户输入。

#### Scenario: 允许交互

- **WHEN** 模式为 `interactive`、终端支持交互，且当前步骤需要用户输入
- **THEN** 按该业务的提示和默认值规则获取输入

#### Scenario: 必要输入缺失

- **WHEN** 当前步骤缺少必需的用户输入，且不允许交互
- **THEN** 报告无法交互错误 43，停止该操作

#### Scenario: 可选确认

- **WHEN** 不允许交互，且当前步骤的确认可以跳过
- **THEN** 跳过提示，按该业务的非交互规则继续处理

### Requirement: 共享认证结果

搜索和前台下载 SHALL 在同一次命令中复用[认证结果](../authentication/spec.md)。

#### Scenario: 下载准备就绪

- **WHEN** 已取得本次凭证、书籍详情和卷列表
- **THEN** 按[选卷规则](../volume-selection/spec.md)确定下载范围，仅对选中的卷预览或下载

#### Scenario: 准备失败

- **WHEN** 建立站点连接、认证或查询书籍失败，且无法继续
- **THEN** 报告相应错误，不启动文件传输
