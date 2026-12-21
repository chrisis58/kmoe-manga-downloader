# 本地配置

## Purpose

用户可以保存常用下载选项、镜像及登录信息，也可以在单次命令中覆盖默认值。已有配置在升级后应继续可读。

## Requirements

### Requirement: 配置读写

系统 SHALL 在用户目录的 `.kmdr` JSON 文件中保存 `option`、`username`、`cookie`、`base_url` 和 `cred_pool`。每次 `config` 调用执行一项配置操作。

#### Scenario: 初次使用

- **WHEN** 没有配置文件且用户目录可写
- **THEN** 保存默认配置并使用默认镜像

#### Scenario: 兼容历史凭证

- **WHEN** 已保存的凭证缺少 `quota_known`
- **THEN** 按额度已知处理

#### Scenario: 保存并查看镜像

- **WHEN** 用 `config --base-url` 保存镜像后执行 `config --list-option`
- **THEN** 返回保存的镜像及当前选项，`toolcall` 对应字段为 `base_url` 和 `option`。设置时不验证站点可用性

### Requirement: 选项校验

`config --set` SHALL 按输入顺序校验并保存 `key=value`，忽略键值首尾空白，保留值中的等号，跳过没有等号的项。

#### Scenario: 有效选项

- **WHEN** 设置已存在且可写的目录、正整数并发数、非负重试数、非空代理或回调，或指定[支持的下载格式](../download/spec.md#requirement-下载方式)
- **THEN** 保存对应选项，格式统一为小写，使用相对目录时提示用户

#### Scenario: 部分选项无效

- **WHEN** 一组设置中出现未知选项或无效值
- **THEN** 报告校验错误 41，保留此前已保存的选项

### Requirement: 参数优先级

本次显式指定的下载选项 SHALL 优先于持久化选项，缺少两者时使用程序默认值。

#### Scenario: 临时覆盖

- **WHEN** 已保存 `retry=5`，本次下载指定 `--retry 0`
- **THEN** 本次不重试正文传输，保存值仍为 5

#### Scenario: 默认下载设置

- **WHEN** 命令和配置均未设置格式及并发数
- **THEN** 使用 `epub` 和 8 个并发名额

### Requirement: 删除与清空

`config` SHALL 支持删除单个选项、按类别清空或重置全部配置。

#### Scenario: 删除下载选项

- **WHEN** 使用 `--unset` 或 `--delete` 指定选项
- **THEN** 只删除该项，缺少该项时保持原样

#### Scenario: 清除登录

- **WHEN** 执行 `--clear cookie`
- **THEN** 只清除当前用户名及 Cookie，保留凭证池、下载选项和镜像

#### Scenario: 按范围清空

- **WHEN** 执行 `--clear option` 或 `--clear all`
- **THEN** 前者仅清空下载选项，后者重置全部配置，包括凭证池
