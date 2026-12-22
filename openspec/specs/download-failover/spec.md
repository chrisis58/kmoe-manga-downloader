# 下载故障切换

## Purpose

用户启用凭证池后，某个账号失效或额度不足时，其他可用账号可以继续下载同一卷。换号不改变下载方式，也不应掩盖普通请求错误。

## Requirements

### Requirement: 下载前刷新

启用凭证池时，预览和下载 SHALL 在[刷新范围](../credential-pool/spec.md#requirement-刷新范围)内按需更新账号状态。

#### Scenario: 快速认证后预览

- **WHEN** 账号需要刷新且已过冷却期
- **THEN** 即使使用快速认证，预览仍可联网刷新

### Requirement: 下载额度估算

预览和下载 SHALL 将默认账号与其他活跃账号计入[余额汇总](../credential-pool/spec.md#requirement-汇总可用余额)。

#### Scenario: 默认账号也在池中

- **WHEN** 默认账号与池中活跃账号同名
- **THEN** 该账号的余额只计一次

#### Scenario: 合计未知

- **WHEN** 无法确定本次合计余额
- **THEN** 仍允许预览

### Requirement: 凭证池状态保存

使用凭证池预览或下载后，系统 SHALL 尝试保存更新后的凭证池状态。

#### Scenario: 保存失败

- **WHEN** 无法保存更新后的凭证池
- **THEN** 报告保存失败，保留本次预览或下载结果

### Requirement: 单账号目标并发量

系统 SHALL 支持按总并发数的比例设置单账号目标并发量。

#### Scenario: 单账号使用全部并发名额

- **WHEN** 允许单账号使用全部下载并发名额
- **THEN** 单账号的目标并发量等于本次下载的总并发数

### Requirement: 执行期预留

系统 SHALL 在每卷下载时依照[候选顺序](../credential-pool/spec.md#requirement-候选顺序)尝试[预留额度](../credential-pool/spec.md#requirement-预留下载额度)。

#### Scenario: 本地余额不足

- **WHEN** 候选账号的可分配余额不足
- **THEN** 按需刷新，仍不足或无法预留时尝试下一账号

### Requirement: 本地用量确认

系统 SHALL 将本地用量与文件保存结果分开处理，按[预留结算规则](../credential-pool/spec.md#requirement-结算预留额度)记账。本地记录无法证明站点实际扣费。

#### Scenario: 传输未完成

- **WHEN** Refer 取链或 Direct 首次请求文件时已确认用量，随后下载失败
- **THEN** 保留已确认的本地用量，文件仍按实际传输结果判定

#### Scenario: 已有目标文件

- **WHEN** 预留后因目标文件已存在而跳过该卷
- **THEN** 不增加本地用量

### Requirement: 切换条件

系统 SHALL 仅在下载明确报告登录失效或额度不足时换号重试，保留本卷的下载方式。

#### Scenario: 账号无法继续使用

- **WHEN** 下载确认登录失效或站点明确拒绝额度
- **THEN** 将失效凭证标为无效，或对额度耗尽账号按需刷新。本卷继续尝试其他候选

#### Scenario: 普通请求失败

- **WHEN** 请求失败但未确认为账号或额度问题
- **THEN** 保留该卷的请求错误，不因此换号

#### Scenario: 候选耗尽

- **WHEN** 没有可用账号承担该卷下载
- **THEN** 该卷报告无可用凭证错误 23
