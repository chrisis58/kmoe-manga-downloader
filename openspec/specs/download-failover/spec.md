# 下载故障切换

## Purpose

记录 --use-pool 的执行顺序、可用额度、凭证切换和结算触发点。

基线观察：Refer 取链通过 HTTP 状态检查后，即使站点随后返回业务拒绝，本地也可能已经记账并跳过近期刷新。站点实际扣费情况未知。

基线依据：[`FailoverDownloader.py`](../../../src/kmdr/module/downloader/FailoverDownloader.py)、[`ReferViaDownloader.py`](../../../src/kmdr/module/downloader/ReferViaDownloader.py)、[`download_utils.py`](../../../src/kmdr/module/downloader/download_utils.py)、[`pool.py`](../../../src/kmdr/core/pool.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)、[`test_cred_schedule.py`](../../../tests/test_cred_schedule.py)。

## Requirements

### Requirement: 池级准备

启用 --use-pool 时，系统 SHALL 在进入通用下载或预览之前尝试刷新候选凭证，保留 method 指定的下载方式。

#### Scenario: 快速认证后预览

- **WHEN** 下载同时启用 `--fast-auth --use-pool --explain`，已选卷，当前账号符合[自动刷新条件](../credential-pool/spec.md)且不在冷却期
- **THEN** 预览前仍联网查询该账号，查询成功后用新资料估算额度，结束时尝试保存凭证池

#### Scenario: 预估可用额度

- **WHEN** 默认账号及其他 ACTIVE 账号的额度均已知
- **THEN** 按用户名排除重复的默认账号后，将其他活跃账号余额与默认账号余额相加

#### Scenario: 部分额度未知

- **WHEN** 默认账号或其他计入估算的活跃账号额度未知
- **THEN** 返回未知总额度，允许继续预览

#### Scenario: 同步失败

- **WHEN** 网络或页面解析异常导致刷新未能返回账号资料，且未确认登录失效
- **THEN** 保留该账号原有状态，继续处理其他候选

#### Scenario: 刷新返回额度未知的账号

- **WHEN** 资料查询成功返回账号，但因必要额度字段无法解析而标记为额度未知
- **THEN** 用返回的账号状态和额度信息更新池中记录，不再沿用先前的已知余额

#### Scenario: 刷新确认登录失效

- **WHEN** 刷新时确认账号登录失效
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

- **WHEN** 该账号所用额度记录刚更新，仍在刷新冷却期内
- **THEN** 复用现有状态，跳过本次联网查询，同账号的并发刷新也适用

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

凭证池 SHALL 在单卷下载报告登录失效或额度不足时继续选择候选，保留本卷选择的下载方式。

#### Scenario: 凭证失效

- **WHEN** 下载报告当前账号登录失效
- **THEN** 将该凭证标为 INVALID，继续遍历其他候选

#### Scenario: 站点拒绝额度

- **WHEN** 下载报告当前账号额度不足
- **THEN** 先标记 QUOTA_EXCEEDED，再进入受冷却限制的资料刷新流程
- **AND** 无论实际刷新、跳过联网或刷新失败，本卷都继续寻找下一候选

#### Scenario: 未识别为登录失效的接口拒绝

- **WHEN** Refer 取链通过 HTTP 状态检查，但站点返回业务码 401，未识别为登录失效或额度限制，且没有剩余重试次数
- **THEN** 报告请求失败，不单凭该业务码将账号标为 INVALID 或切换账号

#### Scenario: 其他异常

- **WHEN** 单卷下载因其他未处理的异常失败
- **THEN** 将异常交还上层，不继续按账号轮换

#### Scenario: 候选耗尽

- **WHEN** 所有候选均被跳过或触发换号
- **THEN** 该卷抛出无可用凭证错误 23，由多卷流程收集
