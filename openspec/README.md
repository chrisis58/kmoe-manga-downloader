# kmdr 行为基线

这 14 份规格记录用户和调用方在使用 kmdr 时可以依赖的行为，覆盖前台命令行、共享业务引擎、进程内下载任务和独立的 Kmoe 协议库。旧后台进程、跨进程进度查询和 `toolcall` 的 NDJSON 输出已移除，迁移方式见[2.0 迁移说明](../docs/migration-2.0.md)。独立的 companion 客户端、构建发布脚本和未交付的设计不在范围内。

## 业务需求与约束

| 需要判断的问题 | 规格 |
| --- | --- |
| 本次设置和已保存的偏好如何生效？首选站点不可用时怎么办？ | [本地配置](specs/configuration/spec.md) · [站点访问](specs/site-session/spec.md) |
| 何时可以复用登录信息？余额未知时还能否下载？ | [认证与账号状态](specs/authentication/spec.md) |
| 如何找到书籍？怎样区分空书单、内容受限和数据损坏？ | [搜索与关注列表](specs/catalog/spec.md) · [书籍详情与卷列表](specs/book-details/spec.md) |
| 哪些卷会入选？预览估算和下载前检查分别计算哪些卷？ | [选卷与过滤](specs/volume-selection/spec.md) · [下载计划与执行](specs/download/spec.md) |
| 多账号如何分配额度？哪些失败允许换号？ | [凭证池](specs/credential-pool/spec.md) · [下载故障切换](specs/download-failover/spec.md) |
| 何时跳过、续传或重新下载？哪些卷会触发回调？ | [文件传输与回调](specs/file-transfer/spec.md) |
| 批次如何入队、去重和取消？一卷最终失败会影响哪些任务？ | [下载批次与卷任务](specs/download-tasks/spec.md) |

## 命令行与 Python 调用契约

- [命令行](specs/cli/spec.md)定义输入的作用范围、交互条件、操作选择和结果展示。
- [共享业务引擎](specs/engine/spec.md)定义终端和独立 Python 调用方共用的业务操作、资源生命周期、配置独占和身份隔离规则。
- [Kmoe 协议调用](specs/kmoe-client/spec.md)定义如何使用调用方自己的会话访问站点，以及如何在不启动引擎时复用书卷模型。

## 维护原则

判断一条规则是否值得写进规格，可以先问 **如果这条规则改变，用户或调用方会看到什么差异？** 保留影响选择、结果、错误、持久化数据或兼容性的约束。

### 规格粒度

| 层级 | 划分依据 |
| --- | --- |
| Spec | 一组业务边界清晰的相关能力 |
| Requirement | 一项能够独立变更、独立验收的行为或约束 |
| Scenario | 同一行为在正常、异常或边界条件下可观察、可验证的结果 |
| 测试用例 | 验证场景所需的具体输入、样本和断言 |
| 源码 | 实现行为的算法、数据结构和执行步骤 |

一条 Requirement 涉及多项行为时，用以下问题判断是否需要拆分。

1. 能否只改变其中一项，同时保持其余行为不变？
2. 能否单独判断这一项是否符合预期？
3. 编写增量规格时，是否需要单独将这一项标为 `MODIFIED` 或 `REMOVED`？

能独立变更和验收的行为分别写成 Requirement。例如，[切换默认账号](specs/credential-pool/spec.md#requirement-切换默认账号)的认证要求可以单独调整，不影响添加与移除凭证或维护账号备注与优先级。

同一行为在不同条件下的结果分别写成 Scenario。例如，[预留下载额度](specs/credential-pool/spec.md#requirement-预留下载额度)时，已知余额不足和余额未知对应不同的处理结果，两个场景归在同一条需求下。

拆分已有需求时，逐项核对原有约束和场景覆盖，并更新指向旧标题的引用。

### 内容归属与更新

以[书籍详情](specs/book-details/spec.md)为例，规格说明从详情页取得查询卷列表所需的 Book Hash，以及缺失时如何报告。源码决定怎样提取，测试用不同的页面样本验证兼容性。具体命令和参数写法见命令帮助和[项目使用说明](../README.md)。

共用规则只在所属能力定义一次，其他规格引用并补充差异。业务规格说明操作本身，前端规格说明用户如何发起操作、补充输入和读取结果。

计划改变行为时，在 `changes/` 中说明差异，验证实现后再同步并归档。内部重构沿用现有行为基线。已知缺陷及其复现条件可记入本地 `openspec/known-issues.md`，该文件不随仓库分发。

## 本地核对

使用 OpenSpec 校验规格结构。

```sh
npx --yes @fission-ai/openspec@2.4.1 validate --all --strict --no-interactive
```

核对实现时，将测试进程的 `HOME`、`USERPROFILE` 和 `KMDR_TEST_DIR` 指向临时空目录，避免读写真实的 `~/.kmdr`。以下命令只运行离线测试，无法验证真实站点、账号或文件下载。

```sh
python -m pytest -q -p no:cacheprovider tests --ignore=tests/test_kmdr_download.py
```
