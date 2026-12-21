# 文件传输与回调

## Purpose

描述最终文件、单流临时文件、分片探测与续传、合并及回调边界。

基线依据：[`download_utils.py`](../../../src/kmdr/module/downloader/download_utils.py)、[`misc.py`](../../../src/kmdr/module/downloader/misc.py)、[`DirectDownloader.py`](../../../src/kmdr/module/downloader/DirectDownloader.py)、[`ReferViaDownloader.py`](../../../src/kmdr/module/downloader/ReferViaDownloader.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 输出路径与跳过

系统 SHALL 使用可读的安全文件名处理书名目录与最终文件名，替换非法字符并去除首尾空白。

#### Scenario: 正常保存

- **WHEN** 未另行指定目标目录或格式，书名为 A，卷名为 B
- **THEN** 在当前目录的 A 子目录保存 [Kmoe][A][B].epub，按需创建目录

#### Scenario: 已有同名文件

- **WHEN** 普通或分片传输入口发现最终文件路径已存在
- **THEN** 上报 skipped 并返回，不获取文件来源、不执行成功回调
- **AND** 只检查存在性，不额外验证内容

### Requirement: 单流写入

普通下载 SHALL 先写入最终文件名加 .downloading 的临时文件，读取成功后再改名。

#### Scenario: 可续传文件

- **WHEN** Direct 普通下载或 VIP Refer 普通下载发现临时文件已有 N 个字节且 N 大于 0
- **THEN** 发出 Range 为 bytes=N- 的请求，并以追加模式写入

#### Scenario: 不可续传文件

- **WHEN** 非 VIP Refer 走普通下载或由分片回退至单流
- **THEN** 从头写入，不沿用原临时文件的断点

#### Scenario: 取消传输

- **WHEN** 正在单流写入或处理分片时协程被取消
- **THEN** 传播取消，已写入的临时数据保留在磁盘

### Requirement: 重试预算

普通正文或单个分片 SHALL 在默认 3 次重试之外先执行 1 次尝试。

#### Scenario: 普通请求失败

- **WHEN** 持续发生可重试的正文读取异常且重试数为 1
- **THEN** 首次失败后等待再尝试一次，耗尽后上报失败并传播异常

#### Scenario: 额度异常

- **WHEN** 下载遇到明确的额度异常
- **THEN** 向上层传播，不消耗本地传输重试预算反复请求

### Requirement: 分片探测与回退

分片模式 SHALL 先用 GET 请求 bytes=0-0，解析 Content-Range 以取得完整大小。

#### Scenario: 支持范围请求

- **WHEN** 探测通过 HTTP 状态检查，返回可解析的 0-0 范围和完整长度
- **THEN** 按文件大小计算分片，对各片请求对应区间，正文传输共用下载并发名额

#### Scenario: 不支持范围请求

- **WHEN** 探测通过 HTTP 状态检查，但 Content-Range 缺失、无法解析、总长度未知或区间不符
- **THEN** 清理本次已登记的分片和合并临时文件，复用已取得的 URL，从头进行单流下载
- **AND** 成功后沿用原目标路径，下载完成回调仅执行一次

#### Scenario: 探测请求被拒绝

- **WHEN** 探测返回 HTTP 416，或持续返回 HTTP 503 直至[通用重试](../site-session/spec.md)耗尽
- **THEN** 传播请求错误，不回退到单流。正文的 `--retry` 设置不改变探测的重试预算

### Requirement: 分片合并

系统 SHALL 按序号管理分片，只有所有分片的实际字节数均与预期相同时才合并。

#### Scenario: 部分分片存在

- **WHEN** 文件 .mp.001.downloading 已部分写入
- **THEN** 从该片起点加已有字节数继续请求，已达到预期长度的片跳过网络下载

#### Scenario: 分片错误或长度不符

- **WHEN** 分片重试耗尽后缺片，或有分片长度超过预期
- **THEN** 校验失败，不将不完整数据发布为最终文件

#### Scenario: 分片完整

- **WHEN** 所有分片长度正确
- **THEN** 按顺序写入 .mp.downloading，改名为最终文件并清理分片

### Requirement: 完成回调

配置了非空 callback 时，系统 SHALL 在下载完成后用书籍 b 和卷 v 格式化并执行回调。

#### Scenario: 回调模板引用书籍和卷信息

- **WHEN** 书名为 A、卷名为 B、页数为 120，回调模板为 `notify "{b.name}" "{v.name}" {v.pages}`
- **THEN** 执行 `notify "A" "B" 120`
- **AND** 模板可引用书籍和卷的其他属性，如 `{b.id}`、`{b.url}`、`{v.id}` 和 `{v.size}`，没有单独的文件路径参数

#### Scenario: 回调失败

- **WHEN** 文件已成功落盘但回调异常
- **THEN** 保留文件，不因回调失败重新下载

#### Scenario: 分片回退后成功

- **WHEN** 回退到普通下载后完成写入
- **THEN** 由外层执行完成回调一次
