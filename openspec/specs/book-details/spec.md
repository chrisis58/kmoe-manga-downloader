# 书籍详情与卷列表

## Purpose

描述按链接读取详情、识别页面和校验卷记录的边界。

基线依据：[`BookUrlLister.py`](../../../src/kmdr/module/lister/BookUrlLister.py)、[`utils.py`](../../../src/kmdr/module/lister/utils.py)、[`structure.py`](../../../src/kmdr/core/structure.py)、[`error.py`](../../../src/kmdr/core/error.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 详情读取

程序 SHALL 使用书籍 URL 的路径请求详情，并为卷查询保留适用的 Cookie。

#### Scenario: 移动页面

- **WHEN** 链接路径为 /m/c/123.htm
- **THEN** 按 /c/123.htm 的桌面路径请求，书籍信息保留输入链接

#### Scenario: 普通页面

- **WHEN** 首次读取详情成功且未显式提供 Cookie
- **THEN** 从该响应取得卷查询使用的 Cookie

#### Scenario: 需要凭证

- **WHEN** 详情被识别为内容屏蔽且本次认证可用
- **THEN** 等待本次认证并携带账号 Cookie 再试一次，卷查询沿用该 Cookie
- **AND** 再次屏蔽时传播内容受限错误 44

### Requirement: 书籍字段与卷标识

系统 SHALL 从详情页提取书名、书籍 ID、可见标签和请求卷列表所需的标识。

#### Scenario: 核心字段缺失

- **WHEN** 详情缺少书名元素、缺少书籍 ID 元素，或 ID 值缺失、为空或仅含空白
- **THEN** 报告解析错误 53，保留具体字段的诊断标识。书名元素存在但文本为空时，不触发书名元素缺失错误

#### Scenario: 卷标识的兼容写法

- **WHEN** 详情脚本包含 `Kmoe.book("hash")` 或 `Kmoe.book(dispBook, getHash("hash"))`
- **THEN** 两种写法均使用 `hash` 作为卷列表查询标识

#### Scenario: 站点脚本变化

- **WHEN** 第一个能提取非空字符串的 `Kmoe.book` 调用包含多个字符串参数
- **THEN** 优先选择最后一个由至少 16 个十六进制字符组成的字符串，没有匹配项时取最后一个非空字符串

#### Scenario: 卷标识缺失

- **WHEN** 详情中无法从任何可识别的 `Kmoe.book` 调用中取得卷标识
- **THEN** 报告解析错误 53，诊断标识为 BOOK_HASH_MISSING

#### Scenario: 解析错误反馈

- **WHEN** 向调用方展示书籍或卷列表的页面解析异常全文
- **THEN** 错误说明包含具体诊断标识和预填的 GitHub Issue 链接
- **AND** 链接使用 page_structure_change.yml 模板，预填应用版本和诊断标识

### Requirement: 卷列表校验

系统 SHALL 保留站点卷序并区分合法空列表与损坏的数据。卷大小以 MB 表示。

#### Scenario: 空书籍

- **WHEN** 响应对象含有空的 voldata 数组
- **THEN** 返回空卷列表

#### Scenario: 响应无效

- **WHEN** 响应不是 JSON、顶层不是对象或 voldata 不是列表
- **THEN** 分别报告 VOLUME_JSON_INVALID、VOLUME_RESPONSE_INVALID 或 VOLUME_LIST_INVALID

#### Scenario: 单条记录无效

- **WHEN** 记录不足 12 项，或卷 ID、卷名、类型、索引、大小无法解析
- **THEN** 报告包含记录位置或字段信息的解析错误，终止本次列卷

#### Scenario: 非关键页数缺失

- **WHEN** 卷记录其余字段有效但页数无法转成整数
- **THEN** 保留该卷，页数置为 0
