# 认证与账号状态

## Purpose

界定登录、已保存 Cookie、快速认证和账号资料降级的适用条件。

基线依据：[`bases.py`](../../../src/kmdr/core/bases.py)、[`LoginAuthenticator.py`](../../../src/kmdr/module/authenticator/LoginAuthenticator.py)、[`CookieAuthenticator.py`](../../../src/kmdr/module/authenticator/CookieAuthenticator.py)、[`LocalPoolAuthenticator.py`](../../../src/kmdr/module/authenticator/LocalPoolAuthenticator.py)、[`utils.py`](../../../src/kmdr/module/authenticator/utils.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 账号登录与保存

系统 SHALL 使用 `login -u` 指定的用户名和通过 `-p` 或交互输入的密码登录。启用自动保存时，登录和普通 Cookie 认证取得的凭证均会写入当前账号及凭证池。

#### Scenario: 密码省略

- **WHEN** 登录时没有传入密码且可交互
- **THEN** 隐藏输入内容并提示输入密码

#### Scenario: 无法询问密码

- **WHEN** 已建立站点会话，登录省略密码且不可交互
- **THEN** 报告业务错误 43

#### Scenario: 认证被拒绝

- **WHEN** 登录请求通过 HTTP 状态检查，但响应无法解析为 JSON，或返回的 JSON 对象缺少 msgid、其值为空或为非成功字符串
- **THEN** 报告登录错误 21

#### Scenario: 自动保存在线认证结果

- **WHEN** login 成功，或 status、search、download 通过普通 Cookie 认证取得凭证，且自动保存成功
- **THEN** 将用户名和 Cookie 写入当前配置，按用户名新增或替换池中记录
- **AND** 快速认证只读取本地凭证，pool add 的登录步骤也不自动切换当前账号

#### Scenario: 保存异常

- **WHEN** 已获得有效凭证，但保存时发生操作系统错误
- **THEN** 保留本次认证结果并允许后续操作继续

### Requirement: Cookie 认证

使用已保存登录信息时，系统 SHALL 根据账号资料检查会话有效性，并合并站点返回的 Cookie。

#### Scenario: 没有凭证

- **WHEN** 普通 Cookie 认证找不到已保存的 Cookie
- **THEN** 提示登录并报告错误 21

#### Scenario: 明确失效

- **WHEN** 资料请求重定向至登录页并被识别为登录失效
- **THEN** 报告登录错误，即使执行下载也不按普通网络故障降级

#### Scenario: 仅下载时容错

- **WHEN** 下载的账号预检遇到客户端请求异常、超时或页面解析异常
- **THEN** 以原 Cookie 继续，优先复用同名缓存，缺失时构造临时凭证
- **AND** 标记额度未知，其他命令不使用此层下载专用回退

### Requirement: 资料页降级

系统 SHALL 从多个脚本与资料字段读取账号状态，并区分未知额度与已知的零余额。

#### Scenario: 仅缺少重置日

- **WHEN** 普通额度和页面展示的 VIP 额度均能读出总量与已用量，但某项缺少重置日
- **THEN** 该项默认每月 1 日重置，额度仍标记为已知

#### Scenario: 无法提取额度

- **WHEN** 资料可访问，但普通额度或页面展示的 VIP 额度缺少总量或已用量，或对应数值无法解析
- **THEN** 将 `quota_known` 设为 false，保留可识别的 VIP 信息，账号标为 ACTIVE，允许继续尝试下载

#### Scenario: 已知额度

- **WHEN** 成功解析普通和可用的 VIP 额度
- **THEN** 将各项的「总量减已用量」直接相加，合计大于 0.1 MB 时标为 ACTIVE，否则标为 QUOTA_EXCEEDED
- **AND** 下载估算使用[凭证池的可用余额规则](../credential-pool/spec.md)

### Requirement: 快速认证

--fast-auth SHALL 仅在支持的操作中使用与当前用户名匹配的本地 ACTIVE 凭证。

#### Scenario: 命中缓存

- **WHEN** 搜索或下载启用快速认证且当前账号有可用记录
- **THEN** 复用池中凭证，跳过认证阶段的联网预检。站点连接和[下载时的凭证池刷新](../download-failover/spec.md)不受影响

#### Scenario: 未命中缓存

- **WHEN** 搜索或下载启用了快速认证，本地池为空或当前账号没有 ACTIVE 记录
- **THEN** 报告登录错误 21，不切换到其他账号

#### Scenario: 限制命令

- **WHEN** login 或 status 带有 --fast-auth
- **THEN** 仍执行对应的在线登录或 Cookie 校验
