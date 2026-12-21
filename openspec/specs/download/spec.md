# 下载计划与执行

## Purpose

覆盖前台下载的格式、方式、预览、额度提示及多卷汇总。

基线依据：[`base.py`](../../../src/kmdr/module/downloader/base.py)、[`DirectDownloader.py`](../../../src/kmdr/module/downloader/DirectDownloader.py)、[`ReferViaDownloader.py`](../../../src/kmdr/module/downloader/ReferViaDownloader.py)、[`FailoverDownloader.py`](../../../src/kmdr/module/downloader/FailoverDownloader.py)、[`misc.py`](../../../src/kmdr/module/downloader/misc.py)、[`defaults.py`](../../../src/kmdr/core/defaults.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 下载方式

下载 SHALL 支持 method 1 和 2，并按书籍 ID、卷 ID、格式和 VIP 链接选项请求来源。默认方式为 1。

#### Scenario: Refer 模式

- **WHEN** 使用 method 1
- **THEN** 携带 Cookie 请求链接接口，业务码 200 时使用返回的 URL，并携带 X-Km-From 下载头
- **AND** 非 200 业务响应的消息含有“達到下載額度限制”时抛出额度错误 22，由上层处理

#### Scenario: Direct 模式

- **WHEN** 使用 method 2
- **THEN** 按书籍和卷信息构造站点下载路径，直接单流请求、范围探测及正常分片请求均携带当前账号 Cookie
- **AND** 探测后是否改用单流，按[文件传输的回退条件](../file-transfer/spec.md)判断

#### Scenario: 格式及 VIP 选项

- **WHEN** 下载 epub 或 mobi
- **THEN** 站点格式值分别为 2 和 1，只有传入 --vip 且所用账号有 VIP 额度对象时才请求 VIP 链接

### Requirement: 传输选择

系统 SHALL 根据下载方式、账号类型和分片开关选择单流或分片传输。

#### Scenario: 禁用优先

- **WHEN** 同时给出 --disable-multi-part 和 --try-multi-part
- **THEN** 两种方式均使用普通下载

#### Scenario: Refer 默认选择

- **WHEN** 未禁用分片且选择 Refer
- **THEN** VIP 账号使用分片，非 VIP 账号默认单流，指定 --try-multi-part 后也尝试分片

#### Scenario: Direct 默认选择

- **WHEN** 未禁用分片且选择 Direct
- **THEN** 不区分账号类型，先尝试分片

### Requirement: 预览计划

非空选择使用 --explain 时 SHALL 检查目标文件并计算预计额度，不请求实际下载链接、不传输文件、不执行完成回调。

#### Scenario: 已有部分文件

- **WHEN** 已选择 3 MB 和 7 MB 两卷，前者目标文件已经存在
- **THEN** 预估仅计 7 MB，分别列出待下载卷和跳过卷

#### Scenario: 预览工具输出

- **WHEN** 以 toolcall 预览非空选择
- **THEN** 返回 book、format、target_path、to_download、skipped、estimate_quota_usage_mb 和 avai_quota_mb
- **AND** 路径为绝对目录，额度数值按两位小数舍入，未知余额为 null

### Requirement: 实际下载前提示

实际执行 SHALL 用所选全部卷的大小之和与已知可用额度比较，包含之后可能跳过的卷。

#### Scenario: 余额不足且可交互

- **WHEN** 估算总量大于可用余额
- **THEN** 询问是否继续，默认拒绝，拒绝时不启动卷下载

#### Scenario: 余额未知或不可交互

- **WHEN** 余额未知，或余额已知不足但无法交互
- **THEN** 不因本地估算直接阻止下载，由实际请求决定结果

### Requirement: 卷级汇总

系统 SHALL 并发处理已选卷并收集单卷异常。toolcall 的汇总以选中卷数为 total，按收到的终态回调统计 completed、failed 和 skipped。

#### Scenario: 空选择

- **WHEN** 没有选中任何卷，即使提供 --explain
- **THEN** 直接结束，toolcall 返回书名以及全部为 0 的 total、completed、failed、skipped

#### Scenario: 部分失败

- **WHEN** 一卷抛出普通异常且同批仍有其他卷运行
- **THEN** 等待其余卷的结果，不因该异常主动取消其他卷
- **AND** 常规终端输出异常信息，toolcall 抑制常规展示并返回汇总，汇总成功码不保证全部卷成功

#### Scenario: 收到完成、失败与跳过通知

- **WHEN** 选中三卷，各卷分别上报一次 completed、failed 和 skipped
- **THEN** toolcall 汇总的 total 为 3，三个状态的计数各为 1
