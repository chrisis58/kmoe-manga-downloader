# refactor-application-layers · 实施核对

最近复验针对 `dev/2.0` 的 `317baa2`，非已发布版本。此前阶段（`7d68241`）的联网、安装与静态样张记录保留，不作为本轮结果。本文是实施方证据，不是用户验收、规格同步或归档。

| 维度 | 核对结果 |
| --- | --- |
| 完整性 | 本轮 69/69 项；后续专项见 EX-1、EX-2。七份增量中新增 48、修改 6、移除 17 条；无重命名。 |
| 正确性 | 54/54 条新增或修改要求均定位到实现和测试组，按 132 个场景核对。跨登录会话仍未实证，不等同于全部场景通过。对照旧版行为确认 17 条移除。 |
| 一致性 | 公开契约、惰性依赖、终端选择、协议客户端与调度边界符合设计；`src`、`tests` 的 Ruff 检查和 181 个文件格式核对通过。原生平台结果不能由静态检查替代。 |

## 本轮验证范围与后续专项

1. **5.6 通过**：Windows 3.9 / 3.13、WSL2 Ubuntu 22.04 普通用户 3.10 均完成[固定双角色实测](../../../tests/lifecycle/README.md)。同一配置竞争者返回 14，正常释放后双向重开；另起一对新进程，持锁者直接以 86 退出、未执行引擎清理，竞争者随后取得独占并写回重开。同进程、别名、符号链接、进入取消、初始化故障和关闭的回归均通过。跨登录会话、注销后仍持锁及 macOS 专项另列 [EX-1、EX-2](tasks.md#后续专项验证不计入本轮-56未验证不视为通过)，不改变功能约束。
2. **9.8 通过**：[CI](../../../.github/workflows/unit-test.yml) 在 `317baa27f8564872cc5262550fadd54b84137167` 的[开发分支推送运行](https://github.com/chrisis58/kmoe-manga-downloader/actions/runs/51759960171)六项全部成功。此前 `0c1b77f` 的 Ubuntu 26.04 缺 Python 3.9 包，Windows 存在默认编码差异和旧版扩展路径失败。现固定 Ubuntu 22.04、启用 UTF-8 模式，另测 CP1252 有效配置及歧义拒绝；修正 Windows 解析父目录时扩展前缀丢失。`49c1ed0` 的 Ubuntu 3.13 隔离探针未就绪，限定仅 Windows 检查保留文件名并补充脱敏诊断后，重跑整个矩阵通过。

| 平台 | Python 版本 | 每个版本的全量结果 | 固定双进程正常及异常退出 |
| --- | --- | --- | --- |
| Windows | 3.9.13 / 3.13.17 | 1469 通过、47 跳过 | 均通过 |
| Ubuntu 22.04 | 3.9.25 / 3.13.18 | 1458 通过、58 跳过 | 均通过 |
| macOS | 3.9.13 / 3.13.17 | 1458 通过、58 跳过 | 平台条件不执行，见 EX-2 |

逐作业核对 1516 项源码用例：37 项历史对照、10 项依赖真实站点的测试未运行，非 Windows 另跳过 11 项 Win32 专测。三平台均执行同进程竞争、取消和退出收尾。独立冷启动、无终端调用、离线重建及仓库外安装均成功，各作业安装后最后一组 57 项通过。没有用普通作业代替跨登录会话验证。

本地 `49c1ed0`：Windows 两版全量各 1467 通过、47 跳过，WSL 1456 通过、58 跳过（另有 11 项 Win32 专测）。WSL 默认用户另跑独占与隔离专项 61 通过、11 跳过。`317baa2` 增加两项诊断过滤回归，Windows 两版固定双角色、隔离单测各 31 项通过。以下保留先前轮次记录，不累计。

## 最近复验：前台兼容与传输反馈（仅离线）

| 当前源码环境 | 收集 | 通过 | 跳过 | 失败 | 独立无终端用例 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Windows / CPython 3.9.25 | 1505 | 1458 | 47 | 0 | 1 通过 |
| Windows / CPython 3.13.15 | 1505 | 1458 | 47 | 0 | 1 通过 |
| WSL2 Ubuntu 22.04 / CPython 3.10.12 | 1505 | 1449 | 56 | 0 | 1 通过 |

- 统一以 `python -B -m tests.offline` 分进程收集、运行 `tests` 及 `tests/integration/check_headless.py`。历史 37、真实站点 10 项不在本轮执行；Linux 另跳过 9 项 Win32 专测。未使用个人配置或凭证。Ruff 检查、格式核对、`git diff --check`、OpenSpec 严格校验通过。
- WSL 在原生临时目录使用本机已有依赖的纯 Python 实现，不代表第三方 Linux C 扩展或安装包验证。默认环境的 127.0.0.1 走虚拟接口，模拟站连接超时，备用站 DNS 被离线保护阻断。全量和无终端复验改用临时用户与网络命名空间，仅启用 `lo`，不更改宿主路由。普通用户另跑 `tests/lifecycle` 下的 `test_exclusive.py`、`test_scope.py`、`test_config_writes.py`，32 通过、9 项 Win32 专测跳过，覆盖同进程原生文件锁、不同目录、符号链接、初始化故障、取消与原子保存，不重复计入全量。macOS 按本轮要求暂缓。
- 对照[交互演示](../../../assets/kmdr-demo.gif)与[日志演示](../../../assets/kmdr-log-demo.gif)，恢复逐卷文件名与跳过原因、可信完成速度和零剩余时间、日期与启停行、分片完成、累计重试和回退。保留 2.0 的批次汇总、首败处理及脱敏。合并快照下的警告与重试去重见[终端回归](../../../tests/cli/test_transfer_display.py)，重定向 UTF-8 与长行见[入口回归](../../../tests/cli/test_entry.py)，查重、池刷新和配置保存结果见[管理回归](../../../tests/cli/test_management.py)。
- 复核发现的两处误合并风险已加[分片回归](../../../tests/progress/test_transfer.py)：实际分片 `206` 缺少可信范围或与请求位置、探测总长矛盾时拒绝追加；写满后又收到多余块或关闭失败时恢复原断点，不能在重试或重提时误发成功回调。主动取消仍保留已成功写入的数据。首次保存配置失败不再断言只在内存生效，覆盖退出重试成功和持续失败。

## 单独授权的联网验证（Windows / CPython 3.13.15）

仅本轮获准。使用当前源码、已有环境凭证、独立临时主目录和配置、工作区及目标，未使用用户配置。保留 HTTPS 域名和证书校验，来源逐跳检查，跨域匿名。本机内置站点使用系统 DNS 合成地址，首次地址检查在登录前中止；后续允许同一系统映射的 HTTPS 域名，不放行私网 IP 目标。以下计数分轮记录，不推断实际额度扣减。所有已联网轮次均确认临时环境清理，未留存响应、凭据或下载文件；初始化失败的两个仓库内空目录也已非递归清理。联网授权现已结束，不得据此再跑。

1. [只读与四策略](../../../tests/live_readonly.py)：初轮登录及额度解析成功，匿名搜索返回业务码 21，详情 191 卷，预览没有取源。按 CLI 实际登录路径复核，认证搜索返回 21 条，详情仍为 191 卷。对 51044 的番外 2202（估算 0.3 MB）依次运行 Refer、Direct、池 Refer、池 Direct；每种均预览无额外请求，单并发、重试 0、无 VIP、无回调、无分片。**4/4 通过**。Refer 2 次、Direct 2 次，正文 4 份，各 361,990 字节，ZIP、CRC、EPUB 类型及容器校验通过，逐字节一致。池中只有本次账号，未用真实多账号切换。
2. [原十项站点测试](../../../tests/test_kmdr_download.py) 经[独立受限入口](../../../tests/live_suite.py)运行。首轮三卷发出 3 次 Refer，2 个正文响应通过长度检查，另一个被验证脚本的逐卷 0.6 MiB 限制拦截，退出 50；不是产品成功记录。用户另行授权重测该项。恢复原三卷合计 `<1.8 MiB` 条件并加每卷 1 MiB 上限后，**10/10 通过，未跳过**。本次完整轮次为 14 卷次、5,995,136 字节，11 次 Refer、5 次 Direct 请求（含 2 次范围探测）。覆盖多卷及三并发、镜像链接和 MOBI、移动链接、两种 VIP 选项、禁用分片、固定本地标记回调；不把站点文字代入 shell。VIP 参数覆盖不代表实际按 VIP 计费。

## 终端显示核对

- 对照 `v1.4.0.a4` 的进度定义、状态配色、选择及列表视图。原先 40/60/80/120 列的长中文名遮挡状态和字节数，成功及失败共 8 个场景可复现，修复后均通过。宽屏显示蓝色文件名、彩色中文状态、一位小数百分比、进度条、字节数和 `[ 速度 , 剩余时间 ]`；文件名放不下时先显示卷名，短窗口优先失败、在途卷及汇总。公开任务快照新增可选 `filename`，仅为目标文件名，非完整路径。保留批次汇总与失败首因。
- 真实 CLI 用例经 Rich 100 列交互流捕获：10/10 末帧汇总、光标恢复、无降级；14/14 完成行含 `100.0%` 与括号列。进程设置 `NO_COLOR`，彩色批次为 0。另在本地回环站走同一终端命令，分别验证有色和无色；[进度测试](../../../tests/terminal/test_download.py)核对各阶段 ANSI、速度、空闲、换行与清理，[列表测试](../../../tests/terminal/test_tables.py)覆盖选书选卷、搜索、配置、凭证池、预览、24–120 列及普通文本。短窗口优先级调整在联网轮次后离线验证，没有重复下载。
- [100 列静态样张](tui-preview.html)从当前 Rich 渲染器导出，使用虚构数据和示例主题，不是原生终端截图。未核查特定终端字体、主题或窗口管理器的像素效果。

## 前阶段离线实测记录（7d68241 工作树）

| Windows 环境 | 当前源码收集 | 当前源码全量 | 分包阶段独立冷启动 | 分包阶段新 venv 安装后 |
| --- | ---: | --- | --- | --- |
| CPython 3.9.25 / pytest 8.4.2 | 1398 | 1351 通过，47 条件跳过，0 失败 | 11 个独立节点通过 | 1 + 1 + 52 通过 |
| CPython 3.13.15 / pytest 9.1.1 | 1398 | 1351 通过，47 条件跳过，0 失败 | 11 个独立节点通过 | 1 + 1 + 52 通过 |

- 源码：`python -B -m tests.offline --collect-only -q tests`、`python -B -m tests.offline -q -rs --tb=short tests`。入口先隔离主目录、工作区和配置，清除站点环境变量，禁用缓存插件和外连；虚构数据、内存替身和本机回环。两版 aiohttp 均为 3.13.5。外层 Windows 文件沙箱拒绝 Python 临时目录初始化，获准后重跑相同命令，未关闭测试审计。没有裸跑 pytest、过滤失败或调 ACL。
- 冷启动逐节点分进程，不叠加到全量：`tests/contracts/check_imports.py` 三条导入、一次注册、两个公开样例，`tests/lifecycle/check_cold.py`、`check_legacy.py` 缺失和已存两节点、协议独立导入及无终端示例。3.9 的 pathlib 额外 `os.open` 审计使用同解释器一次只读样本校准，两种配置重验均过。
- 跳过分类：37 项仅在历史对照入口运行，10 项真实站点用例按原有账号条件在离线入口跳过，单独联网结果见上，不叠加。历史结果不替代当前源码：[配置对照](../../../tests/lifecycle/README.md) 中 `v1.0.0`、`v1.2.5`、`v1.3.0`、`b91410c` 每版 8 项已补齐 3.13，3.9 见原交接；兼容写回丢失自定义镜像确认标记时须重新明确授权。
- [安装复现](../../../tests/packaging/README.md)：3.13 用本地缓存及原 PEP 517 后端构建分包阶段工作树（本轮 TUI 修改前），通用 wheel `1.4.0a4.post16.dev0+7d68241`（Git 动态版本，不是发布 2.0），分包后两次 SHA-256 均为 `4bf9d709fc9039e074cd605f2805402fd5474bebc63a249b66e257a8324e3fa9`。本地 3.9 缺兼容构建后端及部分依赖 wheel，改为 3.13 构建、3.9 安装执行。仅第三方依赖 aiohttp、yarl、multidict、propcache、frozenlist、tomli、async-timeout、exceptiongroup、markdown-it-py 从本机 3.9 安装记录校验逐文件 SHA-256 后在临时目录重封，未从开发环境复制项目代码到测试路径。未验证本地 3.9 自身构建能力。
- 两次均为仓库外全新 venv，禁用索引、无可编辑安装、`pip check` 成功。仅复制测试、示例及测试配置，清除 `PYTHONPATH`、`-o pythonpath=`，显式插件核验已加载的每个应用模块位于该 venv 的 `site-packages` 且属于发行记录。独立协议、无终端分别一项，另 52 项含命令入口及版本、四组合、跨批、释放和三版配置 UTF-8/GBK。测试命令仍由 `tests.offline` 执行。产物、依赖副本和 venv 均随临时环境清理。
- `ruff check --no-cache`、`ruff format --no-cache --check` 对修改或新增且存在的 134 个 Python 文件通过，`git diff --check HEAD` 通过。既有 `.pytest_cache` 枚举权限警告未处理。`openspec validate --all --strict --no-interactive`：14 通过（13 份主规格及 1 项变更），0 失败；`git status --short -- openspec/specs` 为空，未提前同步。

## 规格到实现

下列路径相对于 `src/kmdr/` 当前工作树，引擎内部路径省略 `engine/`。测试路径相对于 `tests/`，按组覆盖同一要求的正例、拒绝及并发场景。未把未执行的平台条件标成通过。

分包后根目录保留六个公开模块，内部子包不在导入时装配组件。`_downloads/single.py` 按本次 `FileSource` 处理身份、确认及续传，`_downloads/failover.py` 委托具体组件，不按展示名判断。`download_execution/test_strategies.py:33` 仅新增两个测试组件，未修改调度器或导出表，即可用自定义策略名跨实现提交、带身份断点续传且仅结算一次。

| 增量 | 要求分组与证据 |
| --- | --- |
| `engine` 24 新增 | 前端调用、契约兼容、结果错误、管理边界：`_runtime/engine.py:31`、`_config/manager.py`、`_accounts/manager.py`、`errors.py:87–140`、`views.py:214–388`，对应 `contracts`、`callers`、`integration`。独占及兼容写回：`_runtime/exclusive.py:18–186`、`_config/store.py:118–207`，对应 `lifecycle`、`accounts/test_roundtrip.py`；独占范围见 5.6。账号共享、管理冲突、额度边界、缓存与并发刷新、旧响应、远端优先、保存和参数：`_accounts/store.py:271–363,387–450`、`_accounts/pool.py:26–77,166`、`_runtime/context.py:158–173`，对应 `accounts`、`lifecycle/test_config_writes.py`。替换、作用域、并发隔离、惰性初始化与关闭：`_runtime/context.py:120–295`，对应 `callers`、`lifecycle`、`scheduling`。站点归属、网关、身份和信息保护：`_site/queries.py:27–127`、`_site/gateway.py:83–208`、`_site/mirrors.py:89–96`、`_transfer/request.py:53–86`，对应 `gateway`、`integration`、`download_execution/test_revoked_attempt.py`。 |
| `download-tasks` 13 新增 | 接收、跨实现、去重、互斥、原子入队：`_scheduling/tasks.py:106–187`；共享并发、查询、观察及观察者隔离、主动取消、失败传播、收尾和历史：`_scheduling/tasks.py:187–348`、`_scheduling/progress.py:28`、`_transfer/files.py:65,298`。对应 `scheduling` 三组、`progress`、`download_execution`。 |
| `kmoe-client` 5 新增 | 独立会话、错误、离线模型、不可变共享和旧路径：`kmoe/client.py:96–268`、`kmoe/models.py`、`core/structure.py`；对应 `kmoe`、`contracts/test_models.py`、`contracts/check_imports.py`。 |
| `download` 5 新增、1 修改、1 移除 | 详情规划及绑定 `_downloads/planning.py:39–146`，独立进度、展示无关结果、终态和汇总 `views.py:246–388`、`_scheduling/progress.py:28`、`_scheduling/tasks.py:187–348`。对应 `planning`、`progress`、`scheduling`、`download_execution`。对照旧规格 87–94 行，移除“多卷独立执行”的失败互不影响：最终失败仅停止同批其余工作，其他批次继续。 |
| `cli` 1 新增、5 修改 | 选择、入口帮助、交互、余额确认、执行与结果：`frontend/terminal/arguments.py:17–99`、`routes.py:7–22`、`commands.py:104–226`、`download.py:37–82,130–259`。对应 `cli`、`terminal`、`integration`。 |
| `background-download` 4 移除 | 对照原规格 9–48 行的启动、任务读取、最终结果及限时等待，旧进程和日志查询均无运行入口。`main.py:4–13` 只进入前台；进程内 `wait` 不接管旧标识。 |
| `toolcall` 12 移除 | 对照原规格 9–125 行的结果/进度分流、字段、搜索、配置、池、预览、批次、后台提交/查询、敏感字段编码器、帮助和解析错误，不再提供机器输出。公开视图继续保护凭证。`cli/test_entry.py:31–98` 对照参数清单并在分派前拒绝旧命令；运行源码中检索旧后台、进程启动、查询、NDJSON、emit、退出刷新及旧注册依赖无命中。shell 完成回调不是后台下载入口。 |

### 九份未改业务规格

| 规格 | 保持的行为及回归 |
| --- | --- |
| `authentication` | 登录、自动保存、Cookie 验证、未知与耗尽、重置日及快速认证：`accounts/test_accounts.py`、`test_refresh.py`、`test_revocation.py`、`kmoe/test_sources.py`。 |
| `book-details` | 桌面/移动链接、受限重查、Hash、卷序及空表：`contracts/test_book_links.py`、`kmoe/test_pages.py`、`gateway/test_query_origins.py`。 |
| `catalog` | 关键词、分页、空关注与解析错误：`kmoe/test_pages.py`、`gateway/test_queries.py`。 |
| `configuration` | 初始化、历史结构、镜像、参数覆盖与清理：`accounts/test_config.py`、`test_confirmed_mirror.py`、`test_roundtrip.py`、`test_kmdr_config_option.py`。旧偏好不等于凭证授权。 |
| `credential-pool` | 增删改、默认切换、刷新及汇总、候选顺序、预留与单次结算：`accounts/test_management.py`、`test_allocation.py`、`test_cred_pool.py`。 |
| `download-failover` | 下载前刷新、估算、保存、账号并发及预留、确认点、仅失效/额度不足换号：`test_cred_schedule.py`、`download_execution/test_strategies.py`、`test_batches.py`。 |
| `file-transfer` | 命名、跳过、保留断点、续传、独立预算、探测回退、分片上限及有序合并、回调：`transfer/test_files.py`、`progress/test_transfer.py`、`download_execution`。 |
| `site-session` | 选站顺序、代理、UA、有限重试及解析错误 53：`gateway`、`lifecycle/test_proxy_options.py`、`test_async_retry_decorator.py`；匿名探测与带身份请求分开。 |
| `volume-selection` | 类型、卷索引、大小上限含等号、按序截取：`planning/test_plans.py`、`test_utils_resolve_volme.py`、`cli/test_pipeline.py`。 |

## 50 项对照

编号对应[任务表](tasks.md#分层重构验收对照)。表内测试名省略 `test_` 与 `.py`，同组不重复累计数量。标注“部分”的项目不据此验收。

| 编号 | 证据与结论 |
| --- | --- |
| 01 | 3.9 新 venv：`packaging/check_wheel`、`kmoe/check_isolation`、`integration/check_headless`。 |
| 02 | `integration/check_headless`、`integration/application`：同引擎连续预览、交错两批及并发查询。 |
| 03 | `scheduling/admission`、`execution`：活动重复、释放后重提。 |
| 04 | `scheduling/admission:78–272`：准备竞态、无容量、部分启动失败均无半批。 |
| 05 | `planning/plans`、`scheduling/execution:17`：预览不取源，只有运行卷预留。 |
| 06 | `scheduling/execution:132`、`download_execution/batches:148`：首个最终失败隔离同批。 |
| 07 | `download_execution/batches:17`：分片和单流实际请求共享上限。 |
| 08 | `download_execution/cancellation:20–225`：阻塞落盘、保留断点、确认后结算。 |
| 09 | `scheduling/observation:211`：1024 卷及 130 个短批回收，默认保留 128 个终态。 |
| 10 | `callers/replacement`、`contracts/api`：替换及可选扩展、失败和取消。 |
| 11 | `cli/registry`、`integration/check_headless`：匹配不构造，业务禁用终端与 Rich。 |
| 12 | `cli/pipeline:101,227`：两种选卷产生一致 ID，复用详情。 |
| 13 | `download_execution/strategies:67,112`、`scheduling/execution:17`：两方式 × 单账号/池。 |
| 14 | `kmoe/check_isolation`、`kmoe/client`：协议独立、会话借用和取消。 |
| 15 | `contracts/models`、`planning/plans`：同一书卷实例与旧路径。 |
| 16 | `gateway/gateway`、`protocol`、`query_retry`：透传、增强和重试。 |
| 17 | `gateway/query_origins`、`contracts/views`、`download_execution/revoked_attempt`：并发隔离和跨端口匿名。 |
| 18 | `lifecycle/check_cold`、`resources`、`planning/plans`：空作用域与预览不建无关资源。 |
| 19 | `lifecycle/resources`、`scheduling/admission`：并发初始化、失败重试及隔离。 |
| 20 | `cli/pipeline:259,287`、`integration/check_headless`：前台等待、中断收尾，取消等待不撤单。 |
| 21 | `lifecycle/refresh_shutdown`、`download_execution/cancellation:225`：关闭等实际收尾。 |
| 22 | `lifecycle/scope`：同类唯一、失败可重试、关闭后拒绝。 |
| 23 | `gateway/queries`、`progress/readers`、`download_execution/batches:54`：调用间数据与异常隔离。 |
| 24 | `contracts/execution`、`download_execution/strategies:33,67,168`：抽象类拒绝、基础委托复用及重新取源。 |
| 25 | **部分**：`lifecycle/exclusive`、`scope`、`config_writes`、`offline_pair`；正常及异常退出见 5.6，跨会话等另列 EX-1、EX-2。 |
| 26 | `accounts/roundtrip`、`cli/entry`、`transfer/files:56`：历史字段、常规命令、旧参数拒绝及不改旧分片。 |
| 27 | `callers/management`、`contracts/views`：独立管理和旧视图稳定。 |
| 28 | `scheduling/admission:202,235`：跳过不占位，保留原批和任务标识。 |
| 29 | `contracts/queries`、`download_execution/batches`、`cancellation`：共享认证失败、分片异常与发布事实。 |
| 30 | `cli/pipeline:46`、`scheduling/admission:40`：一次选择、原计划提交、拒绝视图；[迁移说明](../../../docs/migration-2.0.md)。 |
| 31 | 本机双环境全量和独立安装通过，远端六项作业通过，见 9.8。 |
| 32 | `accounts/refresh`、`allocation:45–97`：共享、取消和冷却期不被本地结算推迟。 |
| 33 | `accounts/revocation`、`allocation:97,254`、`download_execution/batches:102`：代次、收敛、余额覆盖与预留。 |
| 34 | `scheduling/observation:28,172`：重复取消、历史淘汰、重启不复用标识。 |
| 35 | `lifecycle/download_parameters`、`cli/entry:135`：覆盖值、错误 41、释放独占。 |
| 36 | `lifecycle/config_writes:46,107`：旧写完成前不放锁，排队写新快照。 |
| 37 | `download_execution/strategies:168,206`：估算过高时只按条件换号，同轮不重放。 |
| 38 | `cli/pipeline:155`、`planning/plans`：检查按全部选中卷，预计用量仅待下载卷。 |
| 39 | `callers`、`lifecycle/check_cold`、`integration/application`：六类契约，不从前端取内部资源。 |
| 40 | `scheduling/observation:28`、`integration/application`：跨实现提交不改变计划策略。 |
| 41 | `scheduling/observation:86`：首帧、间隔合并和直达终态。 |
| 42 | `scheduling/observation:172`、`integration/check_headless`：慢读、离开、淘汰不干扰其他观察者。 |
| 43 | `terminal/download:74,370–524`：手动刷新、交互空闲时钟、退出无残余回调。 |
| 44 | `integration/application`：静态导入检查及实际请求栈守卫；`lifecycle/proxy_options`：敏感连接值仅在引擎使用。 |
| 45 | `accounts/conflicts`、`lifecycle/refresh_shutdown`：冲突 24、重试与重启。 |
| 46 | `accounts/accounts`、`management`、`allocation:155`：仅 Cookie、汇总警告和动态候选顺序。 |
| 47 | `integration/application`、`lifecycle/download_binding`：临时降级不扩散，预览和执行沿用上限。 |
| 48 | `download_execution/strategies:234`、`revoked_attempt`：取链、文件确认点与异常结算。 |
| 49 | `scheduling/admission:202`、`observation:172`：准备时新发布文件、已登记等待者跨淘汰。 |
| 50 | `cli/entry:31`、`cli/commands`：`profile` 等价分派、参数及配置清单。 |

## 独审返工与边界

- 旧镜像探针按匿名 HEAD、登录表单、签发资料、查询身份分别核对；`gateway/test_legacy_mirror.py` 与 `test_query_origins.py` 覆盖。旧用例原先允许探测期间撤权后仍携 Cookie；现要求旧来源仅匿名并返回 44。交付后每次发出凭证前按实际来源复核，失去授权则阻止下一跳，不代表能撤回已送达网络库的在途请求。
- 账号与执行独审发现的临时授权共享、旧结果复活、临时余额、身份收敛保留未结算量、预览内轮换、脱离池成员被确认失效、分片部分启动回收及排队后篡改均已修正。`accounts/test_allocation.py:224–339`、`download_execution/test_revoked_attempt.py:54–187`、`transfer/test_files.py:169`、`scheduling/test_admission.py:151` 在最新双版本全量通过，先前专项红例不再是当前失败。
- 未检出额外需要修正的业务偏差。用户完成原生验证与验收前，保持本变更未归档，主规格仍为旧基线。
