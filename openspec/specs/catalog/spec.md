# 搜索与关注列表

## Purpose

用户可以按关键词分页搜索书籍，也可以在下载时从关注列表选书。两种操作对空结果的处理不同，均应保留有效的书籍信息。

## Requirements

### Requirement: 关键词搜索

`search` SHALL 使用本次认证账号按关键词和页码搜索，默认查询第 1 页。结果包含书名、链接及可用的 ID、作者、状态、更新时间和语言或连载标签。

#### Scenario: 分页与精简输出

- **WHEN** 通过 `toolcall` 搜索
- **THEN** 返回 `total_pages`、`page`、本页数量 `count` 和 `books`，总页数未知时按 1 处理
- **AND** 指定 `--minimal` 时，每本书仅返回 `name` 和 `url`，分页和计数不变

#### Scenario: 本页无匹配

- **WHEN** 搜索没有匹配的书籍
- **THEN** 正常返回空列表，本页数量为 0

### Requirement: 关注列表解析

系统 SHALL 保留关注列表中具有有效链接的书籍，区分空书单和无法识别的书单。

#### Scenario: 部分信息缺失

- **WHEN** 部分书籍缺少作者或更新状态，另有记录缺少链接
- **THEN** 保留有链接的书籍，缺失的可选文本留空，跳过无链接记录

#### Scenario: 无法识别书单

- **WHEN** 无法识别关注列表，或所有书籍记录均损坏
- **THEN** 报告[站点数据解析错误](../site-session/spec.md#requirement-站点数据解析错误)，不将损坏的书单当作空列表

### Requirement: 交互选书

下载未指定 `--book-url` 时，系统 SHALL 按 [CLI 必要输入规则](../cli/spec.md#requirement-交互条件)要求用户从关注列表中按序号选择一本书。

#### Scenario: 选择书籍

- **WHEN** 用户选择有效序号
- **THEN** 查询对应书籍的[详情和卷列表](../book-details/spec.md)，保留目录中的作者、状态和更新时间

#### Scenario: 关注列表为空

- **WHEN** 成功读取的关注列表为空
- **THEN** 报告空结果错误 42，不要求输入序号
