# 本地配置

## Purpose

记录用户目录中的 JSON 配置、选项合并规则及增删操作。

基线依据：[`defaults.py`](../../../src/kmdr/core/defaults.py)、[`bases.py`](../../../src/kmdr/core/bases.py)、[`registry.py`](../../../src/kmdr/core/registry.py)、[`structure.py`](../../../src/kmdr/core/structure.py)、[`OptionSetter.py`](../../../src/kmdr/module/configurer/OptionSetter.py)、[`option_validate.py`](../../../src/kmdr/module/configurer/option_validate.py)、[`OptionLister.py`](../../../src/kmdr/module/configurer/OptionLister.py)、[`test_kmdr_config_option.py`](../../../tests/test_kmdr_config_option.py)。

## Requirements

### Requirement: 配置读写

系统 SHALL 在用户目录以 .kmdr 保存 option、username、cookie、base_url 和 cred_pool。

#### Scenario: 首次使用

- **WHEN** 配置文件不存在且目录可写
- **THEN** 初始化并保存默认配置，未指定站点时使用默认镜像

#### Scenario: 读取历史凭证

- **WHEN** 旧配置中的凭证未包含 quota_known
- **THEN** 默认按额度已知处理

#### Scenario: 查询与设置镜像

- **WHEN** 执行 `kmdr config --base-url https://example.com`，随后执行 `kmdr --mode toolcall config --list-option`
- **THEN** 返回保存的 base_url 字符串 `https://example.com` 和当前 option
- **AND** 设置时不探测站点，保存成功不代表该地址可用

#### Scenario: 同一命令指定多个配置操作

- **WHEN** 同一次 config 调用同时指定设置镜像和写入选项两种操作
- **THEN** 只执行其中一项。需要两项都生效时，分别执行两条命令

### Requirement: 选项校验

执行 `config --set` 选项写入时，系统 SHALL 按输入顺序处理 key=value，按首个等号切分，去除键值两端空白并按键校验。

#### Scenario: 保存有效选项

- **WHEN** 提供 num_workers=4、retry=0、format=EPUB 和非空 callback
- **THEN** 保存整数 4、整数 0、小写 epub 和回调文本

#### Scenario: 无效配置

- **WHEN** 遇到不支持的键、非正并发数、负重试数、空代理、空回调或无效格式
- **THEN** 抛出校验错误 41，已成功写入的前序选项仍会保存

#### Scenario: 目录校验

- **WHEN** 提供 dest
- **THEN** 接受已存在且可写的目录，相对路径只触发提示，其他无效目录校验失败

#### Scenario: 缺少等号

- **WHEN** 一组 --set 参数中某项缺少等号
- **THEN** 跳过该项，继续处理后续选项

### Requirement: 参数优先级

合并持久化设置时，系统 SHALL 仅填充当前命令已定义且值为 None 的参数。

#### Scenario: 命令行覆盖

- **WHEN** 配置保存 retry=5 且下载显式指定 --retry 0
- **THEN** 本次重试值为 0，不修改已保存的 5

#### Scenario: 应用默认值

- **WHEN** 下载没有显式传入格式或并发数
- **THEN** 优先使用已保存选项，均缺失时使用 epub 和 8 个并发名额

### Requirement: 删除与清空

系统 SHALL 区分删除单个选项、清空指定类别和重置全部配置。

#### Scenario: 只删除选项

- **WHEN** 运行 config --unset retry 或 --delete retry
- **THEN** 删除已保存的 retry，保留其他选项，缺少此键时无变化

#### Scenario: 清除当前登录

- **WHEN** 运行 config --clear cookie
- **THEN** 清空当前用户名及 Cookie，保留凭证池、选项和镜像

#### Scenario: 按范围重置

- **WHEN** 运行 config --clear option 或 config --clear all
- **THEN** 前者只清除选项，后者将包括凭证池在内的整份配置重置为默认值
