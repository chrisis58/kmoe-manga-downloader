# kmdr 行为基线

初始基线取自提交 `99faf1a` 的 Python 命令行程序，覆盖用户和调用方依赖的行为。独立的 companion 客户端、构建发布脚本和未交付的设计不在范围内。

## 规格索引

| 能力 | 核对重点 |
| --- | --- |
| [命令行](specs/cli/spec.md) | 命令入口、必要输入与可选确认、共享认证与下载前提 |
| [站点访问](specs/site-session/spec.md) | 镜像优先级、代理、通用重试、解析错误报告 |
| [登录与认证](specs/authentication/spec.md) | 快速认证、登录失效、账号资料降级 |
| [配置](specs/configuration/spec.md) | 历史配置、参数覆盖、校验与持久化 |
| [目录查询](specs/catalog/spec.md) | 分页、精简结果、关注列表选书 |
| [书籍详情](specs/book-details/spec.md) | 移动链接、卷记录解析、可选字段 |
| [选卷](specs/volume-selection/spec.md) | 交互行号、卷索引、过滤顺序 |
| [下载](specs/download/spec.md) | 预览、额度提示、下载方式与多卷汇总 |
| [凭证池](specs/credential-pool/spec.md) | 管理、刷新、调度及本地额度事务 |
| [故障切换](specs/download-failover/spec.md) | 候选过滤、扣费通知及换号条件 |
| [文件传输](specs/file-transfer/spec.md) | 跳过、断点、分片、降级及回调 |
| [工具调用](specs/toolcall/spec.md) | NDJSON、解析阶段协议、错误与脱敏 |
| [后台下载](specs/background-download/spec.md) | 任务提交、进度查询、等待及终态 |

## 如何使用基线

- 以场景中的前置条件判断适用范围。站点会话、认证和选书都可能失败，命令最终报告的错误取决于实际执行路径。
- 区分本地额度结算、站点业务响应和文件落盘。单卷传输异常、批次汇总、后台查询结果及进程退出码也各有含义。
- 基线仍覆盖已交付的 toolcall、NDJSON 和后台下载。记录当前行为不代表未来版本必须保留旧协议或复现已知缺陷。
- 可在本地用 `openspec/known-issues.md` 记录复现条件、实现偏差和处置状态。该清单不随仓库分发，阅读规格与执行校验均无需此文件。

## 本地核对

本次使用 OpenSpec 2.4.1、Node.js 24.13.0 和项目级 Codex Skills。使用 npm 运行该版本的 CLI 需要 Node.js 22.20.0 或更高版本。仓库无需添加 Node.js 运行时依赖。

```sh
npx --yes @fission-ai/openspec@2.4.1 list --specs
npx --yes @fission-ai/openspec@2.4.1 validate --all --strict --no-interactive
npx --yes @fission-ai/openspec@2.4.1 doctor
```

初次核对在隔离的用户目录和临时下载目录中运行离线测试。执行前将测试进程的 `HOME`、`USERPROFILE` 和 `KMDR_TEST_DIR` 指向临时空目录，避免读写真实的 `~/.kmdr`。

```sh
python -m pytest -q -p no:cacheprovider tests --ignore=tests/test_kmdr_download.py
```

该命令排除了依赖真实站点和账号的下载集成测试。规格校验、源码核对和离线测试不能证明线上镜像、登录或文件下载仍然可用。

## 后续维护

用“替换实现后，调用方仍能验证什么”判断规格的粒度。保留输入、结果、错误和兼容边界。例如，书籍详情需要提供查询卷列表的 Book Hash，站点脚本的不同写法由解析测试覆盖。

跨命令共用的规则在所属能力中定义一次。其他规格链接到对应需求，只说明触发条件、特有结果和例外。例如，[交互条件](specs/cli/spec.md#requirement-交互条件)统一定义必要输入缺失时的处理，[选卷](specs/volume-selection/spec.md#requirement-交互选卷)说明用户如何选择，[下载](specs/download/spec.md#requirement-实际下载前提示)说明跳过额度确认后能否继续。

新提案及行为差异放入 `changes/`，验证实现后再同步和归档。仅修改内部结构时，复用现有行为场景做回归核对。
