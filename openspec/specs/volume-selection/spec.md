# 选卷与过滤

## Purpose

记录命令行卷索引和交互行号的区别，以及过滤和截取的顺序。

基线依据：[`ArgsFilterPicker.py`](../../../src/kmdr/module/picker/ArgsFilterPicker.py)、[`DefaultVolPicker.py`](../../../src/kmdr/module/picker/DefaultVolPicker.py)、[`utils.py`](../../../src/kmdr/module/picker/utils.py)、[`test_utils_resolve_volme.py`](../../../tests/test_utils_resolve_volme.py)。

## Requirements

### Requirement: 卷表达式

选卷表达式 SHALL 支持 all、正整数、两端包含的范围以及逗号分隔的组合。

#### Scenario: 范围与去重

- **WHEN** 表达式为 1-3,3,5
- **THEN** 解析结果包含 1、2、3、5，重叠部分不重复

#### Scenario: 无效编号

- **WHEN** 输入 0、倒序范围、空范围端点或非数字卷号
- **THEN** 报告参数解析错误 12

### Requirement: 参数选卷

提供 --volume 时，系统 SHALL 依次按卷类型、卷索引、最大体积和数量限制筛选，保留原始列表顺序。

#### Scenario: 默认卷类型

- **WHEN** 执行 download --volume all 且没有指定 --vol-type
- **THEN** 返回全部单行本，排除番外和连载

#### Scenario: 指定类型和索引

- **WHEN** 传入 --vol-type seri --volume 12
- **THEN** 仅选择卷索引为 12 的连载记录，连载索引表示起始话数
- **AND** vol、extra 和 all 分别指定单行本、番外和不限类型

#### Scenario: 大小和数量

- **WHEN** 依次有大小为 12、10、8 MB 的三卷符合索引和类型，指定 --max-size 10 --limit 1
- **THEN** 选择大小为 10 MB 的卷，等于上限时保留

#### Scenario: 无匹配结果

- **WHEN** 所有卷均被过滤
- **THEN** 返回空集合，交给下载流程处理

### Requirement: 交互选卷

未提供 --volume 时，系统 SHALL 在可交互终端展示已有的卷列表，用从 1 开始的行号选择。

#### Scenario: 行号和卷索引不同

- **WHEN** 第三行的卷索引为 12，用户输入 3
- **THEN** 选中第三行对应的卷，忽略超出表格范围的行号

#### Scenario: 默认选择

- **WHEN** 用户接受默认 all
- **THEN** 返回本次展示的全部卷，包含不同类型

#### Scenario: 非交互调用

- **WHEN** 已经取得详情但未提供 --volume 且无法交互
- **THEN** 以业务错误 43 结束选卷
