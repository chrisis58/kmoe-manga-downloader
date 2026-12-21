# 选卷与过滤

## Purpose

用户可通过命令行按卷索引筛选，也可以在终端按行号选卷。两种方式对编号和全部选中的含义不同，结果均保留站点顺序。

## Requirements

### Requirement: 卷表达式

选卷表达式 SHALL 支持 `all`、正整数、包含两端的范围和逗号分隔的组合。

#### Scenario: 重叠范围

- **WHEN** 输入 `1-3,3,5`
- **THEN** 选取 1、2、3、5，重叠编号只计一次

#### Scenario: 无效编号

- **WHEN** 输入 0、倒序范围、缺少端点的范围或无效卷号
- **THEN** 报告参数解析错误 12

### Requirement: 参数选卷

`--volume` SHALL 按卷索引匹配。`--vol-type` 支持单行本 `vol`（默认）、番外 `extra`、连载 `seri` 和不限类型 `all`。

#### Scenario: 全部与指定类型

- **WHEN** 只指定 `--volume all`
- **THEN** 选中全部单行本，不包含番外和连载

#### Scenario: 连载索引

- **WHEN** 指定 `--vol-type seri --volume 12`
- **THEN** 只选起始话数为 12 的连载，未匹配时返回空列表

#### Scenario: 大小和数量限制

- **WHEN** 符合类型和索引的卷依次为 12、10、8 MB，指定 `--max-size 10 --limit 1`
- **THEN** 在不超过 10 MB 的卷中取第一卷，即 10 MB 的卷

### Requirement: 交互选卷

未指定 `--volume` 时，系统 SHALL 按 [CLI 必要输入规则](../cli/spec.md#requirement-交互条件)要求用户选卷。行号从 1 开始，忽略越界行号。

#### Scenario: 行号与索引不同

- **WHEN** 第三行的卷索引为 12，用户输入 3
- **THEN** 选中第三行对应的卷

#### Scenario: 接受默认选择

- **WHEN** 用户在选卷提示中接受默认值 `all`
- **THEN** 选中列表中展示的全部卷，包括番外和连载
