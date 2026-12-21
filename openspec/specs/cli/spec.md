# 命令行与调用流程

## Purpose

描述 kmdr 单次命令执行、交互边界及各步骤的依赖。

基线依据：[`main.py`](../../../src/kmdr/main.py)、[`defaults.py`](../../../src/kmdr/core/defaults.py)、[`registry.py`](../../../src/kmdr/core/registry.py)、[`console.py`](../../../src/kmdr/core/console.py)。

## Requirements

### Requirement: 命令入口

命令行 SHALL 根据子命令执行对应操作。默认模式为 interactive，可用全局 --mode 切换到 log 或 toolcall。

#### Scenario: 查看版本

- **WHEN** 运行 kmdr version
- **THEN** 输出当前版本，不启动站点会话

#### Scenario: 本地操作

- **WHEN** 运行 config 或 progress
- **THEN** 交给配置处理或本地任务查询，无需先认证

#### Scenario: 显示帮助

- **WHEN** 正常解析后没有指定子命令
- **THEN** 显示命令帮助

### Requirement: 交互条件

系统 SHALL 仅在 interactive 模式且控制台可交互时启用交互提示。

#### Scenario: 非交互下载

- **WHEN** 在 log 或 toolcall 模式运行前台下载且没有提供书籍 URL
- **THEN** 报告无法交互选书，业务错误码为 43

#### Scenario: 参数位置

- **WHEN** 全局 -v 与 download 子命令的 -v 分别出现
- **THEN** 前者启用详细输出，后者提供卷选择表达式

### Requirement: 共享认证结果

搜索和前台下载 SHALL 允许认证与资料准备并发执行，在同一次操作中共享认证结果。

#### Scenario: 关键词查询

- **WHEN** 执行 search 并且目录查询需要账号
- **THEN** 目录查询等待本次认证的结果，凭证用于发出搜索请求

#### Scenario: 下载准备

- **WHEN** 执行 download 并提供书籍链接
- **THEN** 同时启动认证和书籍详情查询，取得凭证及卷列表后选卷
- **AND** 把本次凭证、书籍及已选卷交给选中的下载器

#### Scenario: 准备失败

- **WHEN** 认证或列卷抛出未被降级处理的业务错误
- **THEN** 向入口报告错误，不进入下载器执行阶段
