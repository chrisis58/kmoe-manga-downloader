# 书籍详情与卷列表

## Purpose

用户可以通过书籍链接获取详情和可选卷。查询结果应能区分没有可下载的卷、内容受限和站点数据无法解析三种情况。

## Requirements

### Requirement: 详情读取

系统 SHALL 支持移动版和桌面版书籍链接，保留用户提供的原链接。

#### Scenario: 移动版链接

- **WHEN** 用户提供移动版书籍链接
- **THEN** 查询对应书籍的详情和卷列表，返回的书籍链接仍为原链接

#### Scenario: 内容受限

- **WHEN** 首次访问时内容被屏蔽，且本次认证可用
- **THEN** 使用该账号重试一次，仍受限则报告错误 44

### Requirement: 书籍字段与卷标识

系统 SHALL 从详情页 HTML 提取书名、书籍 ID、可见标签和查询卷列表所需的 Book Hash。

#### Scenario: 取得书籍详情

- **WHEN** 详情页包含必要的书籍信息和 Book Hash
- **THEN** 返回书籍信息，并使用该 Book Hash 查询对应书籍的卷列表

#### Scenario: 缺少必要信息

- **WHEN** 无法取得书名、有效的书籍 ID 或 Book Hash
- **THEN** 不再查询卷列表，按[站点数据解析错误](../site-session/spec.md#requirement-站点数据解析错误)报告缺失项

### Requirement: 卷列表校验

系统 SHALL 按站点顺序返回各卷的 ID、名称、类型、索引、页数和大小（MB）。

#### Scenario: 书籍暂无卷

- **WHEN** 站点返回有效的空卷列表
- **THEN** 返回空列表

#### Scenario: 缺少可用页数

- **WHEN** 仅页数无法识别
- **THEN** 保留该卷，页数记为 0

#### Scenario: 卷数据损坏

- **WHEN** 无法识别卷列表，或任一卷缺少有效的 ID、名称、类型、索引或大小
- **THEN** 报告[站点数据解析错误](../site-session/spec.md#requirement-站点数据解析错误)，不返回部分列表
