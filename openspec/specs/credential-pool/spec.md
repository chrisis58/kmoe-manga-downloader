# 凭证池维护与调度

## Purpose

描述多账号的持久化、刷新、分层轮询和本地额度事务。逐卷换号见下载故障切换规格。

基线依据：[`pool.py`](../../../src/kmdr/core/pool.py)、[`structure.py`](../../../src/kmdr/core/structure.py)、[`PoolInsertionHandler.py`](../../../src/kmdr/module/pool/PoolInsertionHandler.py)、[`PoolCredSwitcher.py`](../../../src/kmdr/module/pool/PoolCredSwitcher.py)、[`PoolCredRemover.py`](../../../src/kmdr/module/pool/PoolCredRemover.py)、[`PoolCredUpdator.py`](../../../src/kmdr/module/pool/PoolCredUpdator.py)、[`PoolLister.py`](../../../src/kmdr/module/pool/PoolLister.py)、[`test_cred_schedule.py`](../../../tests/test_cred_schedule.py)、[`test_cred_pool.py`](../../../tests/test_cred_pool.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 管理账号

pool SHALL 按用户名管理凭证池，新增账号、更新元数据、选择默认账号和删除账号分别生效。

#### Scenario: 添加账号

- **WHEN** 执行 pool add 并成功登录新账号
- **THEN** 保存凭证及可选备注，命令行未指定 order 时使用 0，保留原默认登录

#### Scenario: 重复添加

- **WHEN** 池中已存在同名用户
- **THEN** 提示重复并结束，不再次登录或追加记录

#### Scenario: 更新与切换

- **WHEN** 用 pool update 修改已有账号的 note 或 order 后执行 pool use
- **THEN** pool update 只更新明确提供的元数据，pool use 将该账号的用户名和 Cookie 写入当前配置
- **AND** 这两个操作均不发起在线认证。在线认证的自动保存另见[认证与账号状态](../authentication/spec.md)

#### Scenario: 移除账号

- **WHEN** 通过 pool remove 移除已有账号
- **THEN** 从池中移除并持久化，不自动清除独立保存的当前 Cookie

#### Scenario: 账号不存在

- **WHEN** 对不存在的账号执行 use、remove 或 update
- **THEN** 返回账号不存在的提示，池记录保持不变

### Requirement: 刷新与统计

pool list SHALL 按需刷新凭证，并汇总 ACTIVE 账号的可用额度。

#### Scenario: 空凭证池

- **WHEN** 执行 pool list 时池中没有账号
- **THEN** 提示先添加凭证，跳过刷新。toolcall 返回的 data 为提示字符串

#### Scenario: 自动刷新

- **WHEN** 未显式要求全部刷新
- **THEN** 排除禁用账号，选择额度未知、普通额度记录早于三天前、未同步用量合计大于 100 MB 或额度耗尽且已到重置时间的账号

#### Scenario: 显式刷新

- **WHEN** 传入 --refresh
- **THEN** 对池中所有账号发起刷新，默认并发数为 3
- **AND** 刷新成功时更新站点资料和额度，保留该记录的 order 和 note
- **AND** 登录失效时标记 INVALID，其他刷新异常保留原凭证

#### Scenario: 汇总余额

- **WHEN** 任意 ACTIVE 账号的额度未知
- **THEN** 合计为未知，否则对 ACTIVE 账号的可用余额求和

### Requirement: 候选顺序

凭证池 SHALL 在存在活跃账号时优先尝试活跃的首选凭证，其余候选按 order 从小到大分层，同层轮换起点。

#### Scenario: 首选账号优先

- **WHEN** 默认账号处于 ACTIVE 且优先级数值高于另一账号
- **THEN** 默认账号先返回，后续候选跳过该用户名

#### Scenario: 同层轮换

- **WHEN** 连续完整遍历同一组同级活跃凭证且未指定首选项
- **THEN** 每次轮换起始账号，跳过不再活跃的凭证

#### Scenario: 没有活跃账号

- **WHEN** 池中没有 ACTIVE 账号
- **THEN** 不产生候选

### Requirement: 本地配额事务

凭证 SHALL 按普通和 VIP 两部分计算余额。各部分以总额减已用和未同步用量，最低为零。可供新预留的额度还需扣减未结算预留。

#### Scenario: 并发预留

- **WHEN** 已知可用 10 MB，第一笔预留 7 MB 尚未结束，第二笔请求 4 MB
- **THEN** 拒绝第二笔预留，第一笔仍占用 7 MB

#### Scenario: 额度未知

- **WHEN** 额度未知且请求预留非零大小
- **THEN** 允许预留并保留本地占用，后续由实际请求判定

#### Scenario: 确认扣费

- **WHEN** 下载器通过扣费通知确认一笔有效预留
- **THEN** 释放对应预留并增加未同步用量，默认优先计入存在的 VIP 额度，否则计入普通额度
- **AND** 同一预留句柄再次结算不重复记账，事务退出时也不会自动撤销已经提交的用量

#### Scenario: 未确认扣费

- **WHEN** 回调报告未扣费，或事务正常退出、异常结束前未收到结算
- **THEN** 回滚仍未结算的预留，不增加未同步用量
