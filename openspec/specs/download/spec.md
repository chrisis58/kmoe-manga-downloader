# 下载计划与执行

## Purpose

用户可以通过预览判断哪些卷还需下载、预计消耗多少额度，再决定是否执行下载。批次结束后，用户可以查看已报告的完成、跳过和失败数量。

## Requirements

### Requirement: 文件格式

系统 SHALL 支持 EPUB 和 MOBI 两种下载格式。

#### Scenario: 指定格式

- **WHEN** 用户选择受支持的格式
- **THEN** 预览与实际下载使用相同的指定格式

### Requirement: 下载方式

系统 SHALL 默认通过 Refer 取得下载链接，也可使用 Direct 直接下载。

#### Scenario: 指定直接下载

- **WHEN** 用户选择 Direct
- **THEN** 直接请求目标文件，无需通过 Refer 取链

#### Scenario: 取链遇到额度限制

- **WHEN** 站点明确拒绝取链并报告额度不足
- **THEN** 将其识别为额度错误 22，便于启用凭证池时按[换号规则](../download-failover/spec.md#requirement-切换条件)处理

### Requirement: VIP 链接选择

系统 SHALL 仅在用户要求且账号具有 VIP 额度记录时使用 VIP 链接。

#### Scenario: 请求 VIP 链接但无对应额度记录

- **WHEN** 账号没有 VIP 额度记录，用户要求使用 VIP 链接
- **THEN** 仍使用普通链接

### Requirement: 传输选择

系统 SHALL 优先遵守禁用分片的选择。允许分片时，Direct 和 VIP 账号的 Refer 默认尝试分片，非 VIP 账号的 Refer 默认使用单流。

#### Scenario: 主动尝试分片

- **WHEN** 非 VIP 账号使用 Refer 并要求尝试分片，且未禁用分片
- **THEN** 允许尝试分片，能否使用由[文件传输](../file-transfer/spec.md#requirement-分片探测与回退)判定

### Requirement: 可用余额来源

预览和下载前检查 SHALL 使用相同的账号范围计算可用余额。未启用凭证池时只计入当前账号，启用时遵循[凭证池下载额度估算](../download-failover/spec.md#requirement-下载额度估算)。

#### Scenario: 其他账号有足够余额

- **WHEN** 未启用凭证池，当前账号余额不足，池中其他账号的余额足以覆盖本次下载
- **THEN** 预览只显示当前账号的可用余额，下载前检查仍判定余额不足

#### Scenario: 当前账号余额未知

- **WHEN** 未启用凭证池，当前账号余额未知，池中其他账号有已知余额
- **THEN** 预览和下载前检查均将可用余额视为未知

### Requirement: 预览计划

已选中卷时，预览 SHALL 给出目标目录、格式、待下载卷、跳过卷、预计用量和可用余额。预览不获取实际下载链接、不传输文件、不触发完成回调。空选择按[卷级汇总](#requirement-卷级汇总)处理。

#### Scenario: 部分目标文件已存在

- **WHEN** 选中的卷中有符合[跳过条件](../file-transfer/spec.md#requirement-跳过已有文件)的文件
- **THEN** 将对应卷列入跳过清单，仅按待下载卷估算用量

### Requirement: 下载前额度检查

实际下载前的额度检查 SHALL 覆盖全部选中卷，包括之后可能跳过的卷。检查结果供调用方判断是否继续。

#### Scenario: 余额只够下载缺失的卷

- **WHEN** 余额足以覆盖预览预计用量，但不足以覆盖全部选中卷
- **THEN** 实际下载前仍判定余额不足

#### Scenario: 余额未知

- **WHEN** 无法确定可用余额
- **THEN** 允许尝试下载，由站点判定额度是否充足

### Requirement: 多卷独立执行

系统 SHALL 支持并发下载多卷，各卷的失败互不影响。

#### Scenario: 部分卷失败

- **WHEN** 一卷失败而同批其他卷仍在下载
- **THEN** 让其他卷继续执行，结束后汇总已报告的结果

### Requirement: 卷级汇总

批次汇总 SHALL 区分选中卷数和已报告的完成、失败、跳过数量。

#### Scenario: 批次结果混合

- **WHEN** 同一批次既有完成的卷，也有失败或跳过的卷
- **THEN** 分别统计各类已报告的结果，保留最初选中的卷数

#### Scenario: 未选中任何卷

- **WHEN** 预览或下载的选择为空
- **THEN** 直接结束，各项卷数均为零
