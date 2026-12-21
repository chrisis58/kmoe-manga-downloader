# 凭证池维护与调度

## Purpose

用户可以保存多个账号、选择默认账号并查看可用额度。凭证池为[逐卷下载](../download-failover/spec.md)提供候选顺序和本地额度管理。

## Requirements

### Requirement: 管理账号

`pool` SHALL 按用户名管理账号，分别保存池中凭证和当前登录信息。

#### Scenario: 添加账号

- **WHEN** 使用 `pool add` 添加新账号并按[账号登录规则](../authentication/spec.md#requirement-账号登录与保存)登录成功
- **THEN** 保存凭证和可选备注，`order` 默认为 0，保留原默认登录

#### Scenario: 重复添加或账号不存在

- **WHEN** 添加同名账号，或对不存在的账号执行 `use`、`remove` 或 `update`
- **THEN** 提示原因，保留原记录

#### Scenario: 更新和切换

- **WHEN** 用 `pool update` 修改备注或优先级，再用 `pool use` 切换账号
- **THEN** 只更新指定的 `note` 或 `order`，将所选账号的用户名和 Cookie 设为当前登录，均无需联网认证

#### Scenario: 移除账号

- **WHEN** 使用 `pool remove` 删除当前账号的池记录
- **THEN** 持久化删除结果，保留单独保存的当前 Cookie

### Requirement: 刷新与统计

`pool list` 和启用凭证池的下载、预览 SHALL 共用账号刷新和余额汇总规则。刷新保留备注和优先级，单个账号查询失败不影响其他账号。

#### Scenario: 自动刷新

- **WHEN** 执行默认的 `pool list` 或准备使用凭证池下载、预览
- **THEN** 排除禁用账号，选取额度未知、普通额度超过三天未更新、未同步用量超过 100 MB 或额度耗尽后已到重置日的账号

#### Scenario: 账号资料查询失败

- **WHEN** 刷新时未能取得账号资料
- **THEN** 确认登录失效时标记为 `INVALID`，其他查询失败保留原记录

#### Scenario: 成功取得资料但额度未知

- **WHEN** 资料查询成功，按[账号资料规则](../authentication/spec.md#requirement-资料页降级)判定额度未知
- **THEN** 更新账号状态，将额度记为未知，不沿用旧余额

#### Scenario: 汇总可用额度

- **WHEN** 查看 `pool list` 或估算启用凭证池时的下载余额
- **THEN** 合计纳入统计的账号余额，任一计入的余额未知时合计为未知
- **AND** `pool list` 列出全部账号的状态和额度，仅将 `ACTIVE` 账号计入合计

#### Scenario: 刷新全部账号

- **WHEN** 执行 `pool list --refresh`
- **THEN** 跳过自动筛选，尝试刷新所有账号
- **AND** `--num-workers` 控制刷新并发数，默认为 3

#### Scenario: 空凭证池

- **WHEN** 执行 `pool list` 时没有已保存的账号
- **THEN** 提示先添加账号，`toolcall` 的 `data` 返回该提示

### Requirement: 候选顺序

凭证池 SHALL 仅提供活跃账号。优先使用活跃的首选账号，其余账号按 `order` 从小到大尝试。

#### Scenario: 首选账号优先

- **WHEN** 首选账号的 `order` 大于另一活跃账号
- **THEN** 仍先尝试首选账号，本轮不重复选择它

#### Scenario: 同级轮换

- **WHEN** 未指定首选账号，连续多次完整遍历同一组同级账号
- **THEN** 轮换首个候选，跳过已不活跃的账号

### Requirement: 本地配额事务

系统 SHALL 分别计算普通和 VIP 余额，每项扣除已用及未同步用量后最低为零。可供预留的余额还需扣除尚未结算的预留。

#### Scenario: 并发预留

- **WHEN** 账号可用 10 MB，已有 7 MB 尚未结算，又请求 4 MB
- **THEN** 拒绝第二笔预留，保留第一笔

#### Scenario: 额度未知

- **WHEN** 无法确定账号余额
- **THEN** 允许预留，实际能否下载由站点决定

#### Scenario: 预留结算

- **WHEN** 一次下载尝试结束
- **THEN** 释放预留，已确认的用量仅记一次，优先计入 VIP 额度，没有 VIP 额度时计入普通额度
- **AND** 未确认的用量不入账，已记账的用量不因随后传输失败而自动撤销
