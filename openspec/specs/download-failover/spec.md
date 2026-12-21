# 下载故障切换

## Purpose

记录 --use-pool 的执行顺序、可用额度、凭证切换和结算触发点。

基线观察：Refer 在链接接口通过 HTTP 状态检查后、解析业务结果前发出扣费通知。本地提交会更新额度记录的 `update_at`，所以即使随后收到业务拒绝，也可能已记账并命中刷新冷却。不能从这一路径推断站点实际扣费。

基线依据：[`FailoverDownloader.py`](../../../src/kmdr/module/downloader/FailoverDownloader.py)、[`ReferViaDownloader.py`](../../../src/kmdr/module/downloader/ReferViaDownloader.py)、[`download_utils.py`](../../../src/kmdr/module/downloader/download_utils.py)、[`pool.py`](../../../src/kmdr/core/pool.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)、[`test_cred_schedule.py`](../../../tests/test_cred_schedule.py)。

## Requirements

### Requirement: 池级准备

启用 --use-pool 时，系统 SHALL 在进入通用下载或预览之前尝试刷新候选凭证，保留 method 指定的下载方式。

#### Scenario: 预估可用额度

- **WHEN** 默认账号及其他 ACTIVE 账号的额度均已知
- **THEN** 按用户名排除重复的默认账号后，将其他活跃账号余额与默认账号余额相加

#### Scenario: 部分额度未知

- **WHEN** 默认账号或其他计入估算的活跃账号额度未知
- **THEN** 返回未知总额度，允许继续预览

#### Scenario: 同步失败

- **WHEN** 刷新候选账号资料时发生网络或解析异常
- **THEN** 保留该账号原有状态，继续处理其他候选

#### Scenario: 刷新确认登录失效

- **WHEN** 账号状态查询抛出 `LoginError`
- **THEN** 将该凭证标记为 INVALID，不再用它尝试本卷

#### Scenario: 保存失败

- **WHEN** 下载或预览收尾时，保存凭证池发生操作系统错误
- **THEN** 提示保存失败，不覆盖下载或预览结果

### Requirement: 执行期预留

系统 SHALL 在单卷执行期间按候选顺序获取账号并发名额、检查余额并尝试预留，不在提交整本书时分配额度。

#### Scenario: 账号并发参数

- **WHEN** 设置 num_workers=8 和 per_cred_ratio=0.5
- **THEN** 按 max(1, int(num_workers × per_cred_ratio)) 计算的单账号目标上限为 4
- **AND** 比例不在 (0, 1] 时按 1.0 计算

#### Scenario: 已知余额不足

- **WHEN** 候选账号额度已知，扣除已有预留后的剩余额度小于卷大小
- **THEN** 按刷新冷却规则尝试同步，仍不足则跳过，未成功预留时也跳过

#### Scenario: 账号刷新冷却

- **WHEN** 准备刷新凭证，所用额度记录的 `update_at` 距今不足 10 秒
- **THEN** 复用现有状态，跳过本次联网查询。等待同账号的其他刷新完成后也会重新检查冷却条件

#### Scenario: 未知额度

- **WHEN** 活跃候选额度未知且预留成功
- **THEN** 允许使用该凭证执行原定下载方式

### Requirement: 扣费通知

系统 SHALL 按首次有效结算通知处理本地预留，事务结束时释放未结算的预留。本地记账不能证明文件已写入或站点已实际扣费。

#### Scenario: Refer 取链

- **WHEN** Refer 成功取得链接并开始正文传输
- **THEN** 取链阶段已发出扣费通知，同一笔预留只记账一次

#### Scenario: Direct 请求

- **WHEN** 单流正文或分片的范围探测请求通过 HTTP 状态检查
- **THEN** 通知扣费，无需等待最终文件写入

#### Scenario: 本地已有文件

- **WHEN** 候选已成功预留额度，传输入口判定目标文件已存在
- **THEN** 跳过本卷，不增加未同步用量，事务结束时该笔预留已释放

#### Scenario: 未进入文件检查

- **WHEN** 实际下载时池中没有活跃候选，即使目标文件已存在
- **THEN** 本卷因没有可用凭证而失败，未到达传输入口，不上报 skipped

### Requirement: 切换条件

凭证池 SHALL 在单卷下载向上抛出 `LoginError` 或 `QuotaExceededError` 时继续选择候选，保留本卷选择的下载方式。

#### Scenario: 凭证失效

- **WHEN** 当前委托抛出 `LoginError`
- **THEN** 将该凭证标为 INVALID，继续遍历其他候选

#### Scenario: 站点拒绝额度

- **WHEN** 当前委托抛出 `QuotaExceededError`
- **THEN** 先标记 QUOTA_EXCEEDED，再进入受冷却限制的资料刷新流程
- **AND** 无论实际刷新、跳过联网或刷新失败，本卷都继续寻找下一候选

#### Scenario: 未识别为登录失效的接口拒绝

- **WHEN** Refer 取链只向上层传播普通请求异常 `ClientResponseError`，例如 HTTP 成功、业务码为 401、未命中额度限制且没有剩余重试次数
- **THEN** 按普通请求异常交还上层，不单凭这一异常将账号标为 INVALID 或切换账号

#### Scenario: 其他异常

- **WHEN** 委托抛出其他未处理的异常
- **THEN** 将异常交还上层，不继续按账号轮换

#### Scenario: 候选耗尽

- **WHEN** 遍历结束，所有候选均被跳过或触发换号，没有委托成功返回
- **THEN** 该卷抛出无可用凭证错误 23，由多卷流程收集
