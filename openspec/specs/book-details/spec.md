# 书籍详情与卷列表

## Purpose

用户通过链接或目录中的书籍记录取得详情和可下载的卷。调用方需要区分书籍暂无卷、内容受限与站点数据损坏。

## Requirements

### Requirement: 书籍链接与来源信息

系统 SHALL 支持移动版和桌面版书籍链接，保留原链接和已有的书籍资料。

#### Scenario: 从关注列表读取详情

- **WHEN** [关注列表](../catalog/spec.md#requirement-关注列表解析)已提供作者、状态和更新时间
- **THEN** 详情保留这些信息及原书籍链接

### Requirement: 受限内容访问

系统 SHALL 允许通过本次认证访问受限书籍，区分访问受限与详情数据损坏。

#### Scenario: 内容受限

- **WHEN** 首次访问被屏蔽且本次认证可用
- **THEN** 使用该账号重新访问，仍被屏蔽时报告内容受限错误 44

### Requirement: 书籍字段与卷标识

系统 SHALL 从详情页取得书名、书籍 ID、可见标签和查询该书卷列表所需的 Book Hash。

#### Scenario: 身份信息不完整

- **WHEN** 无法取得书名、有效书籍 ID 或 Book Hash
- **THEN** 停止列卷，按[站点数据解析错误](../site-session/spec.md#requirement-站点数据解析错误)报告缺失项

### Requirement: 卷列表校验

系统 SHALL 保留站点卷序，允许有效的空列表。每卷应有可用于选择和估算的标识、名称、类型、索引和大小（MB）。

#### Scenario: 页数缺失

- **WHEN** 仅页数无法识别
- **THEN** 保留该卷供选择，页数记为零

#### Scenario: 无法可靠列卷

- **WHEN** 卷列表损坏或有卷缺少必要信息
- **THEN** 报告解析错误，避免将部分结果当作完整书目
