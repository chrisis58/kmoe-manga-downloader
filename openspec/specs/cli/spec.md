# 命令行前端

## Purpose

用户可以在终端逐步完成选书和下载，也可以提供必要输入让任务无人值守地执行。两种方式共用业务规则，区别在于输入来源和确认方式。

## Requirements

### Requirement: 操作入口与帮助

CLI SHALL 提供账号与配置管理、搜索、预览、下载和后台查询入口，并允许用户离线查看操作说明和版本。

#### Scenario: 查看可用操作

- **WHEN** 用户未指定操作或请求帮助
- **THEN** 展示可用操作或当前操作的输入说明，查看帮助和版本无需登录或联网

### Requirement: 参数作用范围

CLI SHALL 将全局选项应用于整次调用，业务选项仅作用于所属操作。

#### Scenario: 本次指定下载选项

- **WHEN** 用户为本次下载指定并发数
- **THEN** 按[配置优先级](../configuration/spec.md#requirement-参数优先级)确定下载并发数，不改变账号列表的刷新并发数

### Requirement: 输入校验

CLI SHALL 在执行业务前拒绝无法识别的参数和不支持的下载方式。

#### Scenario: 输入无效

- **WHEN** 用户指定无法识别的参数或不支持的下载方式
- **THEN** 说明输入错误，不启动下载

### Requirement: 交互条件

CLI SHALL 仅在交互模式且终端支持交互时等待输入。日志模式、工具调用和后台任务均不得等待用户输入。

#### Scenario: 缺少必要输入

- **WHEN** 当前步骤需要补充密码、选书或选卷
- **THEN** 允许交互时请求输入，无法交互时以错误 43 停止该操作

### Requirement: 密码输入保护

CLI SHALL 隐藏用户交互输入的密码。

#### Scenario: 补充密码

- **WHEN** 允许交互且当前操作需要用户输入密码
- **THEN** 读取密码时不在终端回显

### Requirement: 余额不足确认

当[下载前额度检查](../download/spec.md#requirement-下载前额度检查)判定余额不足时，CLI SHALL 按[交互条件](#requirement-交互条件)决定是否请求确认。无法交互时跳过确认，继续尝试下载。

#### Scenario: 交互确认

- **WHEN** 余额不足且允许交互
- **THEN** 询问是否继续，默认拒绝。用户拒绝时不启动文件传输

#### Scenario: 非交互式前台下载

- **WHEN** 余额不足，前台下载使用日志模式，或使用交互模式但终端不支持交互
- **THEN** 在日志中警告额度可能不足，随后继续尝试下载

#### Scenario: 工具调用或后台下载

- **WHEN** 余额不足且下载通过工具调用或后台任务执行
- **THEN** 继续尝试下载，按[工具调用输出规则](../toolcall/spec.md#requirement-结果与进度分流)抑制常规日志警告

### Requirement: 选书

CLI SHALL 优先采用用户指定的书籍链接，缺少链接时遵循[交互条件](#requirement-交互条件)。

#### Scenario: 从关注列表选书

- **WHEN** 未提供书籍链接且允许交互
- **THEN** 按序号从[关注列表](../catalog/spec.md#requirement-关注列表解析)选择书籍，书单为空时报告错误 42

### Requirement: 指定下载范围

CLI SHALL 优先使用用户提供的[卷筛选条件](../volume-selection/spec.md)，将指定的卷号或范围解释为卷索引。

#### Scenario: 直接指定下载范围

- **WHEN** 用户指定卷号、范围或全部卷
- **THEN** 按卷索引筛选，范围包含两端，重叠编号去重。未指定类型时仅选单行本，无效编号或范围报告错误 12

### Requirement: 交互选卷

未指定下载范围时，CLI SHALL 按[交互条件](#requirement-交互条件)处理选卷请求。

#### Scenario: 在列表中选卷

- **WHEN** 用户从展示列表中选卷
- **THEN** 按从 1 开始的行号选择，忽略越界行号。接受默认选择时包含展示的全部类型

### Requirement: 前置操作失败

前置操作失败且无法继续时，CLI SHALL 报告原因并停止依赖该结果的操作。

#### Scenario: 无法取得卷列表

- **WHEN** 下载所需的书籍详情或卷列表读取失败
- **THEN** 报告失败原因，不再选卷或启动文件传输

### Requirement: 认证方式选择

CLI SHALL 根据操作是否需要在线验证决定能否跳过认证预检。

#### Scenario: 快速认证的适用范围

- **WHEN** 用户选择[快速认证](../authentication/spec.md#requirement-快速认证)
- **THEN** 搜索和下载可复用本地凭证，登录和账号状态查询仍需联网

### Requirement: 下载执行方式

CLI SHALL 根据用户选择区分预览、前台下载和后台提交。

#### Scenario: 选择下载目标

- **WHEN** 用户请求预览、前台下载或后台下载
- **THEN** 预览只提供计划，前台下载等待批次结束，后台下载返回可供[查询](../background-download/spec.md)的任务标识

### Requirement: 结果展示

CLI SHALL 按输出模式提供进度、结果及错误信息，保留常规终端与[工具调用](../toolcall/spec.md)各自的反馈方式。

#### Scenario: 批次部分失败

- **WHEN** 批次结束且有卷下载失败
- **THEN** 常规终端显示失败信息，工具调用提供批次汇总
