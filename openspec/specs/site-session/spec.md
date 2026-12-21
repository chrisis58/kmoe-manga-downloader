# 站点连接与重试

## Purpose

界定站点镜像选择、连接配置和通用请求重试的行为。文件传输另有重试预算。

基线依据：[`session.py`](../../../src/kmdr/core/session.py)、[`utils.py`](../../../src/kmdr/core/utils.py)、[`defaults.py`](../../../src/kmdr/core/defaults.py)、[`test_async_retry_decorator.py`](../../../tests/test_async_retry_decorator.py)。

## Requirements

### Requirement: 镜像选择

需要站点会话的命令 SHALL 结合候选镜像、当前配置和书籍链接尝试可用站点。

#### Scenario: 带镜像的书籍链接

- **WHEN** 下载链接包含站点来源
- **THEN** 优先探测链接来源，其次是配置镜像、默认镜像和其余候选，使用通过探测的地址

#### Scenario: 探测重定向

- **WHEN** 探测收到 301、302、307 或 308 且响应带有 Location
- **THEN** 仅凭重定向响应不能判定镜像可用，继续检查候选地址，直至探测获得 HTTP 200 或候选耗尽

#### Scenario: 镜像不可达

- **WHEN** 所有候选地址均未通过验证
- **THEN** 以初始化错误 11 结束准备

### Requirement: 会话参数

会话 SHALL 使用本次有效的代理和请求头配置，并在退出会话作用域时关闭连接。

#### Scenario: 随机标识

- **WHEN** 下载指定 --fake-ua
- **THEN** 创建会话时选取随机 User-Agent

#### Scenario: 常规退出与取消

- **WHEN** 站点命令完成或收到取消
- **THEN** 退出已打开的 HTTP 会话上下文

### Requirement: 通用异步重试

系统 SHALL 对连接异常、超时和可重试状态按预算重试。每次使用通用重试的操作默认共尝试 3 次，含首次尝试。一次命令可包含多次这样的操作。

#### Scenario: 暂时性错误

- **WHEN** 请求抛出连接错误、超时或 HTTP 408、429、500、502、503、504 且仍有预算
- **THEN** 按设置的延时和退避系数等待后重试

#### Scenario: 非重试状态

- **WHEN** 请求报告 HTTP 404
- **THEN** 直接传播错误，无退避等待

#### Scenario: 用尽重试

- **WHEN** 同一操作持续超时，耗尽自身的尝试次数
- **THEN** 将最后一次异常交给调用方处理，调用方仍可按自己的预算重试
