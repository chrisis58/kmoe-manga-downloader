# 后台下载与进度查询

## Purpose

记录后台启动、临时日志和 progress 命令对进度的解释。

基线依据：[`main.py`](../../../src/kmdr/main.py)、[`background.py`](../../../src/kmdr/core/background.py)、[`task_query.py`](../../../src/kmdr/core/task_query.py)、[`defaults.py`](../../../src/kmdr/core/defaults.py)、[`error.py`](../../../src/kmdr/core/error.py)。

## Requirements

### Requirement: 后台启动

download -b 或 --background SHALL 启动独立下载进程，父进程在完成启动后返回，不等待文件传输完成。

#### Scenario: 创建任务

- **WHEN** 后台进程成功启动
- **THEN** 使用含微秒的日期时间作为 task_id，将日志放在系统临时目录的 `kmdr/kmdr_<task_id>.log`
- **AND** 父进程在 toolcall 模式返回 task_id 和 pid

#### Scenario: 子进程参数

- **WHEN** 原始参数包含后台标志和输出模式
- **THEN** 移除后台标志与原输出模式，子进程以 --mode toolcall 运行其余下载参数
- **AND** 标准输入关闭，标准输出和标准错误写入同一个日志文件

### Requirement: 读取任务

progress SHALL 按 task_id 查找对应日志，通过 JSON 行重建每卷最新状态和最后一个结果。

#### Scenario: 日志不存在

- **WHEN** 指定任务没有对应日志
- **THEN** 报告任务不存在，错误码 45

#### Scenario: 日志混合输出

- **WHEN** 日志能按 UTF-8 解码，同一卷多次出现 progress，且文件中有非 JSON 行或尚未写完的 JSON
- **THEN** 忽略无法解析的行，按 volume 名称保留最后一条进度，去掉 type 和 volume 字段

#### Scenario: 进程无最终结果

- **WHEN** 已解析到进度但没有 result
- **THEN** 按未完成处理，toolcall 返回 is_finished=false 和 volumes，不通过 PID 判断完成

#### Scenario: 成功终态

- **WHEN** 最后一个 result 的 code 为 0 且 data 为下载汇总对象
- **THEN** toolcall 返回 is_finished=true、按卷进度及最终汇总字段

#### Scenario: 失败终态

- **WHEN** 最后一个 result 的 code 非零，例如子进程返回登录错误 21
- **THEN** progress 报告任务失败，错误说明包含子进程错误码和消息
- **AND** 以 toolcall 查询时，查询自身的业务码为 10，原始的 21 保留在 msg 中

### Requirement: 等待查询

progress --wait SHALL 接受 0 到 60 的整数秒，默认值为 0。

#### Scenario: 立即查询

- **WHEN** 未指定等待时间或首次读取已有最终结果
- **THEN** 直接返回当前进度或终态

#### Scenario: 限时轮询

- **WHEN** 首读未完成且等待值大于 0
- **THEN** 按约 2 秒的间隔重读日志，检测到结果就返回，否则结束轮询后报告最近进度
