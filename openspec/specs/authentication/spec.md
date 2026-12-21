# 认证与账号状态

## Purpose

用户可通过密码登录、复用已保存的 Cookie 或使用本地凭证。认证结果决定能否继续操作，额度信息不完整时仍可尝试下载。

## Requirements

### Requirement: 账号登录与保存

系统 SHALL 支持用 `-u` 指定用户名、`-p` 提供密码。`login` 或普通 Cookie 认证成功后，自动保存当前用户名和 Cookie，并按用户名更新凭证池。

#### Scenario: 省略密码

- **WHEN** `login` 或 `pool add` 需要登录且未提供密码
- **THEN** 按 [CLI 必要输入规则](../cli/spec.md#requirement-交互条件)获取密码，输入时不回显

#### Scenario: 登录被拒绝

- **WHEN** 站点明确拒绝登录，或登录响应缺少成功标识
- **THEN** 报告登录错误 21

#### Scenario: 保存失败

- **WHEN** 已取得凭证但无法写入本地配置
- **THEN** 提示保存失败，仍允许本次操作使用该凭证

### Requirement: Cookie 认证

普通认证 SHALL 在线校验已保存的 Cookie，并接收站点更新的 Cookie。

#### Scenario: 未登录或登录失效

- **WHEN** 没有已保存的 Cookie，或站点明确要求重新登录
- **THEN** 报告登录错误 21，下载也不能继续使用失效凭证

#### Scenario: 下载预检失败

- **WHEN** 因请求失败、超时或资料解析异常无法完成账号预检，且未确认登录失效
- **THEN** 仅下载可沿用原 Cookie 继续尝试，并将额度标为未知

### Requirement: 资料页降级

系统 SHALL 区分额度已知、额度耗尽和额度未知，保留可识别的 VIP 信息。

#### Scenario: 额度已知

- **WHEN** 可取得普通额度及适用的 VIP 额度总量和已用量
- **THEN** 各项总量减已用量的合计大于 0.1 MB 时标为 `ACTIVE`，否则为 `QUOTA_EXCEEDED`
- **AND** 仅缺少重置日时按每月 1 日处理，额度仍为已知

#### Scenario: 无法确定额度

- **WHEN** 取得账号资料但缺少有效的额度总量或已用量
- **THEN** 返回 `quota_known=false` 和 `ACTIVE`，允许尝试下载

### Requirement: 快速认证

`--fast-auth` SHALL 允许搜索和下载使用当前账号的本地活跃凭证。`login` 和 `status` 仍需在线认证。

#### Scenario: 命中本地凭证

- **WHEN** 凭证池中有当前用户名对应的 `ACTIVE` 记录
- **THEN** 搜索或下载启用快速认证时跳过认证预检，不影响站点访问和[下载时的凭证刷新](../download-failover/spec.md#requirement-池级准备)

#### Scenario: 无匹配凭证

- **WHEN** 快速认证找不到当前账号的活跃记录
- **THEN** 报告登录错误 21，不切换到其他账号
