# kmdr 行为基线

本次基线取自提交 `99faf1a` 的 Python 命令行程序。每份规格的开头列出实现或测试依据。链接指向工作树，追溯首次导入时的行为可在该提交查看同一路径。覆盖范围不含独立的 companion 客户端、构建发布脚本或尚未实现的设计。

## 规格索引

| 能力 | 核对重点 |
| --- | --- |
| [命令行](specs/cli/spec.md) | 命令入口、交互条件、并发准备与共享认证 |
| [站点连接](specs/site-session/spec.md) | 镜像优先级、代理、请求重试 |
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
| [后台下载](specs/background-download/spec.md) | 子进程、日志重建、等待及终态 |

## 已观察到的边界

以下是核对旧代码时发现的限制，供后续变更评估。它们不构成新增兼容性承诺。

- [命令解析](../src/kmdr/core/defaults.py) 接受 `profile` 作为别名，但[入口](../src/kmdr/main.py)只对 `pool` 分派账号管理操作。工具模式的[解析补丁](../src/kmdr/core/patch.py)检查独立的 `toolcall` 参数，不能假设等号形式在解析失败时有相同输出。
- [镜像探测](../src/kmdr/core/session.py)内部捕获了重定向异常。通用重试器的重定向处理能力不能直接推导成探测时会自动跟随跳转。
- [池内凭证](../src/kmdr/core/pool.py)按用户名复用。刷新阶段若已用默认并发值创建对象，[下载阶段](../src/kmdr/module/downloader/FailoverDownloader.py)传入的新值未必覆盖旧值。单凭证比例描述计算目标。
- [文件传输](../src/kmdr/module/downloader/download_utils.py)按路径存在性跳过，单流续传不会全面验证服务端是否接受断点。分片校验按长度进行，未校验内容版本。扣费通知也可能早于正文成功。
- [多卷统计](../src/kmdr/module/downloader/misc.py)来自回调。部分异常发生在回调之前，汇总中的失败数可能小于实际失败卷数。后台查询依赖日志中的最终结果。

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

保留当前已交付行为在 `specs/`。新提案及行为差异放入 `changes/`，验证实现后再同步和归档。仅修改内部结构时，可复用现有行为场景做回归核对。尚未交付的目标不写入正式规格。
