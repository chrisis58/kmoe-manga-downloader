# 工具调用输出

## Purpose

描述 --mode toolcall 的标准输出、异常和参数解析的特殊协议。

基线依据：[`main.py`](../../../src/kmdr/main.py)、[`console.py`](../../../src/kmdr/core/console.py)、[`encoder.py`](../../../src/kmdr/core/encoder.py)、[`patch.py`](../../../src/kmdr/core/patch.py)、[`error.py`](../../../src/kmdr/core/error.py)、[`misc.py`](../../../src/kmdr/module/downloader/misc.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 结果与进度分流

toolcall 模式 SHALL 抑制常规终端展示。进度事件按行立即输出，存在暂存业务结果时在退出时输出最后一份结果。

#### Scenario: 先认证后搜索

- **WHEN** 认证阶段和搜索阶段先后暂存结果
- **THEN** 正常退出时仅输出搜索的最终 result，不单独输出认证结果

#### Scenario: 多卷下载

- **WHEN** 传输报告 downloading、completed、failed 或 skipped
- **THEN** 逐行输出 type 为 progress 的 JSON，保留 volume、size_mb、status 及可用的 percentage
- **AND** 批次结果以 type 为 result 的 JSON 输出，含书名和汇总计数

### Requirement: 结果字段

存在待输出的业务结果时，最终 JSON SHALL 包含 type、code、msg 和 data。

#### Scenario: 正常结果

- **WHEN** 业务层传入非异常结果
- **THEN** code 为 0，msg 为 success，data 保存结果

#### Scenario: 业务异常

- **WHEN** 入口捕获业务异常并将其作为最终结果
- **THEN** 使用异常的数值 code，msg 为错误说明，data 为 null
- **AND** 例如解析错误为 53，字段诊断标识不替代该数值

#### Scenario: 业务结果码与进程退出码

- **WHEN** `kmdr --mode toolcall progress missing` 已进入查询流程，且不存在对应的任务日志
- **THEN** 最终 result 的 code 为 45，data 为 null
- **AND** 入口捕获该错误后正常退出，进程退出码为 0。调用方需要读取业务结果码

#### Scenario: 普通异常

- **WHEN** 最终异常没有 code 属性
- **THEN** 使用默认错误码 50，data 为 null

### Requirement: 敏感字段

工具输出编码器 SHALL 将数据类中标记 sensitive 的字段替换为固定占位符。

#### Scenario: 凭证输出

- **WHEN** 序列化账号或凭证列表中的 Credential
- **THEN** cookies 输出为 `***SENSITIVE***`，保留用户名和额度等未标记字段

### Requirement: 参数帮助与解析失败

命令行参数列表包含独立的 toolcall 标记时，解析器 SHALL 使用专门的 JSON 帮助和错误响应。

#### Scenario: 请求帮助

- **WHEN** 运行 kmdr --mode toolcall download --help
- **THEN** 标准输出包含 code 0、msg 为 usage_info 和参数描述，进程退出码为 0

#### Scenario: 参数校验失败

- **WHEN** 运行 kmdr --mode toolcall download --method 3
- **THEN** 标准错误输出包含 code 13、具体错误信息和空 data，进程退出码为 1
- **AND** 该解析阶段响应不带业务 result 的 type 字段
