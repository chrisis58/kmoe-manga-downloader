# 搜索与关注列表

## Purpose

描述关键词搜索的书籍信息、分页与精简输出，以及下载未指定链接时如何解析关注列表并处理选书结果。

基线依据：[`SearchCataloger.py`](../../../src/kmdr/module/cataloger/SearchCataloger.py)、[`FollowedCataloger.py`](../../../src/kmdr/module/cataloger/FollowedCataloger.py)、[`utils.py`](../../../src/kmdr/module/cataloger/utils.py)、[`CatalogGuidedLister.py`](../../../src/kmdr/module/lister/CatalogGuidedLister.py)、[`test_download_degradation.py`](../../../tests/test_download_degradation.py)。

## Requirements

### Requirement: 关键词搜索

search SHALL 使用本次认证凭证，按关键字和页码请求书籍列表。

#### Scenario: 默认页

- **WHEN** 未指定 -p 且网页缺少总页数信息
- **THEN** 请求第 1 页，总页数按 1 处理

#### Scenario: 完整搜索结果

- **WHEN** 搜索命中的书籍链接路径为 `/c/A123.htm`，标题含高亮标签，页面标示日语和完结
- **THEN** 书籍 ID 为 `A123`，标题去除 HTML 标记，保留原链接、作者和最后更新时间，状态文本合并连载状态与更新信息
- **AND** 只保留页面显示的标签，本例为 `日語`、`完結`。还可识别 `英文`、`停更`

#### Scenario: 搜索没有匹配结果

- **WHEN** 独立执行 search，本页未提取到书籍
- **THEN** 正常返回空列表，toolcall 的 `count` 为 0、`books` 为 `[]`，不触发交互选书的错误 42

#### Scenario: 结构化分页

- **WHEN** 以 toolcall 请求搜索结果
- **THEN** 返回 total_pages、page、count 和 books，count 为本页结果数量

#### Scenario: 精简搜索

- **WHEN** 在 toolcall 搜索中同时传入 --minimal
- **THEN** 每本书只包含 name 和 url，保留分页与计数

### Requirement: 关注列表解析

系统 SHALL 保留有有效链接的书籍，区分缺少可选信息和无法识别的页面。

#### Scenario: 部分记录缺失

- **WHEN** 有效书籍缺少作者或更新状态，同时存在缺少链接的行
- **THEN** 保留有链接的书籍，缺失的可选字段使用空字符串，跳过无效行

#### Scenario: 无可识别记录

- **WHEN** 页面没有任何符合预期结构的列表行
- **THEN** 报告解析错误 53，诊断标识为 FOLLOW_ROWS_MISSING

#### Scenario: 仅有列表表头

- **WHEN** 匹配到的行只有“書名”表头，没有损坏的数据行
- **THEN** 返回空书单，由交互选书流程处理空结果

#### Scenario: 数据行全部损坏

- **WHEN** 至少一条数据行因缺列或缺少有效链接被跳过，且没有提取到任何有效书籍
- **THEN** 报告解析错误 53，诊断标识为 FOLLOW_BOOKS_UNRESOLVABLE

### Requirement: 交互选书

未提供书籍链接时，下载流程 SHALL 在可交互环境中从关注列表选择一本书。

#### Scenario: 指定列表序号

- **WHEN** 用户在有结果的列表中选择第 2 行
- **THEN** 使用第二本书的链接查询详情，并保留来自目录的作者、状态和最后更新信息

#### Scenario: 目录返回空集合

- **WHEN** 选书流程收到空书单
- **THEN** 报告空结果错误 42，不再要求输入序号
