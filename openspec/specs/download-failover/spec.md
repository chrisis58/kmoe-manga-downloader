# 下载故障切换

## Purpose

记录 --use-pool 的执行顺序、可用额度、凭证切换和结算触发点。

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

- **WHEN** 账号资料刷新遇到普通异常
- **THEN** 保留原有状态，明确的登录失败则标记 INVALID
- **AND** 保存凭证池发生操作系统错误时提示，不覆盖下载结果

### Requirement: 执行期预留

系统 SHALL 在单卷执行期间按候选顺序获取账号并发名额、检查余额并尝试预留，不在提交整本书时分配额度。

#### Scenario: 账号并发参数

- **WHEN** 设置 num_workers=8 和 per_cred_ratio=0.5
- **THEN** 按 max(1, int(num_workers × per_cred_ratio)) 计算的单账号目标上限为 4
- **AND** 比例不在 (0, 1] 时按 1.0 计算

#### Scenario: 已知余额不足

- **WHEN** 候选账号的剩余额度小于卷大小
- **THEN** 按刷新冷却规则尝试同步，仍不足则跳过，未成功预留时也跳过

#### Scenario: 未知额度

- **WHEN** 活跃候选额度未知且预留成功
- **THEN** 允许使用该凭证执行原定下载方式

### Requirement: 扣费通知

系统 SHALL 依据首次有效结算通知处理本地预留。通知时机可能早于文件下载完成。

#### Scenario: Refer 取链

- **WHEN** 链接接口通过 HTTP 状态检查
- **THEN** 在解析业务响应前通知扣费，后续重复通知不重复累计同一笔预留

#### Scenario: Direct 请求

- **WHEN** 单流正文或分片的范围探测请求通过 HTTP 状态检查
- **THEN** 通知扣费，无需等待最终文件写入

#### Scenario: 本地已有文件

- **WHEN** 传输入口判定目标文件已存在
- **THEN** 通知未扣费并释放本次预留

### Requirement: 切换条件

系统 SHALL 在登录失效或明确额度异常时尝试下一候选，保留本卷选择的下载方式。

#### Scenario: 凭证失效

- **WHEN** 当前委托抛出登录错误
- **THEN** 将该凭证标为 INVALID，继续遍历其他候选

#### Scenario: 站点拒绝额度

- **WHEN** 明确报告额度不足
- **THEN** 将该账号先标记为额度耗尽并尝试同步，即使刷新失败也继续寻找下一候选

#### Scenario: 其他异常

- **WHEN** 委托抛出其他未处理的异常
- **THEN** 将异常交还上层，不继续按账号轮换

#### Scenario: 候选耗尽

- **WHEN** 没有候选能完成该卷
- **THEN** 该卷抛出无可用凭证错误 23，由多卷流程收集
