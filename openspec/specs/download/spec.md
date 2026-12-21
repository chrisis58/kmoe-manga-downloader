# 下载计划与执行

## Purpose

用户选卷后可以预览计划或执行下载。这里约定下载方式、分片选项、额度提示和多卷结果，区分预览估算与实际下载前的额度检查。

## Requirements

### Requirement: 下载方式

下载 SHALL 支持 `epub` 和 `mobi`，默认用 Refer（`--method 1`）取得下载链接，也可选 Direct（`--method 2`）直接下载。

#### Scenario: 请求 VIP 链接

- **WHEN** 指定 `--vip`
- **THEN** 仅当所用账号具有 VIP 额度时请求 VIP 链接，否则使用普通链接

#### Scenario: 取链被拒绝

- **WHEN** Refer 取链明确遇到额度限制
- **THEN** 报告额度错误 22，启用凭证池时按[故障切换规则](../download-failover/spec.md)处理

### Requirement: 传输选择

系统 SHALL 根据下载方式、账号和分片开关选择传输方式。选择分片后按[分片探测与回退规则](../file-transfer/spec.md#requirement-分片探测与回退)处理。

#### Scenario: 默认选择

- **WHEN** 未指定分片开关
- **THEN** Direct 和 VIP 账号的 Refer 尝试分片，非 VIP 账号的 Refer 使用单流

#### Scenario: 显式选择

- **WHEN** 指定 `--try-multi-part`
- **THEN** 非 VIP 账号使用 Refer 时也尝试分片
- **AND** `--disable-multi-part` 优先级最高，两种下载方式均改用单流

### Requirement: 预览计划

选卷非空时，`--explain` SHALL 按[目标文件规则](../file-transfer/spec.md#requirement-输出路径与跳过)区分待下载和跳过的卷，显示目标目录、格式、预计用量和可用余额，不取下载链接、不传输文件、不执行回调。

#### Scenario: 部分卷已存在

- **WHEN** 选中 3 MB 和 7 MB 两卷，前者已有目标文件
- **THEN** 前者列为跳过，预计用量仅计 7 MB

#### Scenario: 结构化预览

- **WHEN** 通过 `toolcall` 预览非空选择
- **THEN** 返回 `book`、`format`、绝对目录 `target_path`、`to_download`、`skipped`、`estimate_quota_usage_mb` 和 `avai_quota_mb`
- **AND** 额度按两位小数舍入，未知余额为 `null`

### Requirement: 实际下载前提示

实际下载前，系统 SHALL 按全部选中卷的大小检查额度，包含之后可能跳过的卷。余额不足时的继续下载提示属于 [CLI 可选确认](../cli/spec.md#requirement-交互条件)。

#### Scenario: 已知余额不足且可交互

- **WHEN** 全部选中卷的总大小超过可用余额，且允许交互
- **THEN** 询问是否继续，默认拒绝。拒绝时不开始下载

#### Scenario: 余额未知或无法交互

- **WHEN** 余额未知，或额度不足但不允许交互
- **THEN** 允许尝试下载，由实际请求决定结果

### Requirement: 卷级汇总

系统 SHALL 支持并发下载，各卷独立处理。`toolcall` 汇总返回 `book`、选中卷数 `total` 及已报告的 `completed`、`failed`、`skipped` 数量。

#### Scenario: 空选择

- **WHEN** 未选中任何卷，即使指定了 `--explain`
- **THEN** 直接结束，`toolcall` 返回书名和全零的卷数汇总

#### Scenario: 部分失败

- **WHEN** 一卷下载失败，同批其他卷仍在进行
- **THEN** 等待其余卷结束，常规终端显示错误，`toolcall` 返回批次汇总。汇总成功码不保证所有卷均已下载
