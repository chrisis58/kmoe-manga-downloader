# 下载故障切换

## Purpose

启用凭证池后，系统按卷选择账号。此处约定预览如何估算余额、下载何时更换账号，以及本地额度记录与文件保存的关系。

## Requirements

### Requirement: 池级准备

`--use-pool` SHALL 在下载或预览前按[凭证池刷新与统计规则](../credential-pool/spec.md#requirement-刷新与统计)尝试自动刷新。下载流程在刷新冷却期内复用已有状态。

#### Scenario: 快速认证后预览

- **WHEN** 同时启用 `--fast-auth --use-pool --explain`，有账号需要刷新且不在冷却期
- **THEN** 预览前仍联网查询，按刷新结果估算额度

#### Scenario: 估算可用额度

- **WHEN** 计算本次下载可用余额
- **THEN** 计入默认账号和其他活跃账号，同名账号只计一次。合计未知时仍允许预览

#### Scenario: 保存失败

- **WHEN** 下载或预览结束时无法保存凭证池
- **THEN** 提示保存失败，保留本次操作结果

### Requirement: 执行期预留

系统 SHALL 在每卷下载时按[凭证池候选顺序](../credential-pool/spec.md#requirement-候选顺序)尝试预留额度。`--per-cred-ratio` 指定单账号的目标并发比例，默认为 1，目标名额至少为 1。

#### Scenario: 可用余额不足

- **WHEN** 候选账号可供预留的余额不足以下载本卷
- **THEN** 按需刷新，仍不足或无法预留时尝试下一账号

### Requirement: 扣费通知

系统 SHALL 按下载方式确认本地用量，遵循[预留结算规则](../credential-pool/spec.md#requirement-本地配额事务)。本地记账不能证明文件已保存或站点已实际扣费。

#### Scenario: 下载开始

- **WHEN** Refer 的取链请求或 Direct 的正文请求、范围探测通过 HTTP 状态检查
- **THEN** 确认本地用量，无需等到文件保存成功

#### Scenario: 跳过已有文件

- **WHEN** 已预留额度，但按[文件跳过规则](../file-transfer/spec.md#requirement-输出路径与跳过)跳过该卷
- **THEN** 本次不确认用量

### Requirement: 切换条件

凭证池 SHALL 仅在单卷下载确认登录失效或额度不足时换号重试，保留所选下载方式。

#### Scenario: 登录失效

- **WHEN** 实际下载本卷时确认当前账号登录失效
- **THEN** 将账号标为 `INVALID`，本卷继续尝试其他候选

#### Scenario: 站点拒绝额度

- **WHEN** 站点明确报告账号额度不足
- **THEN** 标记额度耗尽并按需刷新，无论刷新结果如何，本卷都继续尝试下一候选

#### Scenario: 其他请求错误

- **WHEN** 网络或站点请求失败，未确认为登录失效或额度不足
- **THEN** 报告该卷的请求错误，不因此换号

#### Scenario: 没有可用账号

- **WHEN** 没有活跃候选，或所有候选均无法承担本卷下载
- **THEN** 该卷报告无可用凭证错误 23
