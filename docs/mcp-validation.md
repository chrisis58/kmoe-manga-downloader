# MCP 实施验证记录

对应 `introduce-mcp-support` 的 A01–A16，供人工验收使用。验证的是 `dev/2.0` 基于 `99c1f75` 的工作树，不是已发布版本。默认离线验收使用临时用户目录、虚构账号、内存站点和回环 HTTP，不读取个人配置或执行真实下载。另行授权的在线演练单独记录，不计入离线通过数。

## 本地结果

Windows x64（build 26300），`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。服务环境为 MCP SDK 2.4.1、Pydantic 2.13.5、Uvicorn 0.58.0。默认环境不安装这些依赖。先准备依赖，再执行下列命令；测试入口和冷节点列表见 [MCP 离线验证](../tests/mcp/README.md) 和 [CI](../.github/workflows/unit-test.yml)。

| 源码环境 | 收集 | 通过 | 跳过 | 失败 | 独立冷节点（另计） |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python 3.9.19 默认 | 1771 | 1721 | 50 | 0 | 12 |
| Python 3.11.9 默认 | 1771 | 1721 | 50 | 0 | 12 |
| Python 3.11.9 服务 | 1925 | 1875 | 50 | 0 | 13 |

功能分包后已复跑三组全量。对比分包前 wheel 与当前源码的实际 `list_tools()`，八个工具的顺序、说明、输入和输出 Schema 完全一致。新增一项扩展隔离回归：仅向一个服务实例注入测试工具，验证发现、调用、参数约束、重名拒绝和另一实例不可见。

```sh
# 默认、服务分别在对应环境执行
python -B -m tests.offline --collect-only -q tests
python -B -m tests.offline -q -rs tests
python -B -m tests.offline --mcp --collect-only -q tests
python -B -m tests.offline --mcp -q -rs tests
```

三组跳过原因相同：37 项仅旧版基线、10 项真实站点、2 项仅 POSIX、1 项 Windows 无符号链接创建权限。3.9.19 全量另加 `--tb=line --maxfail=3`。每组的 12 个独立进程覆盖协议隔离、冷启动、服务命令入口、两种旧镜像、公开导入及示例、旧注册、无终端调用；服务组另有 `--mcp` 服务冷启动，合计 37 项通过。仅执行默认收集不会导入 SDK。

双进程入口 `python -B -m tests.offline_pair_probe`、`python -B -m tests.offline_pair`（默认 3.11.9）、`python -B -m tests.offline_mcp_pair`（服务 3.11.9）均成功。第一条只验证设施；后两条使用真实独立进程。Windows 在系统本地 Temp 下校验一级会话目录，父子进程都检查，另建本次测试根。服务测试中的临时配置使用 Windows DACL 检查替身，不更改系统授权；锁、配置读写、发布和释放均为实际操作。不能据此认定真实私有 DACL 的正例已验证。

### 安装和构建

从仓库根目录用 `python -m pip install --no-index --find-links CACHE ".[mcp]" pytest` 在新环境走通接入演练和客户端示例，`pip check` 成功。另按 [wheel 验证流程](../tests/packaging/README.md) 从本次源码离线重建，分别创建仓库外 venv，并检查模块属于安装清单。以下 `CACHE` 指匹配平台、构建器和目标版本的本地依赖目录：

| 命令 | 目标环境 | 结果（含独立冷节点） |
| --- | --- | --- |
| `python -B -m tests.packaging.verify CACHE` | 默认 3.11.9 | `pip check` 成功，3 + 69 项通过 |
| `python -B -m tests.packaging.verify CACHE --mcp` | 服务 3.11.9 | `pip check` 成功，4 + 76 项通过 |
| `python -B -m tests.packaging.verify CACHE --builder PY311 --mcp` | 服务 3.12.3，构建器 3.11.9 | `pip check` 成功，4 + 76 项通过 |

```sh
ruff check src/
ruff format --check src/
poetry build
openspec validate introduce-mcp-support --strict
openspec validate --all --strict
```

Ruff 0.14.14 检查通过，109 个源码文件格式合规。Poetry 2.3.2 和 poetry-dynamic-versioning 1.10.2 构建 sdist 与 wheel 成功，动态版本 `1.4.0a4.post21.dev0+99c1f75`。核对两种产物均包含 35 个 MCP 前端模块、wheel 的可选依赖标记和运行版本，源码占位版本已还原。两级 OpenSpec 严格校验均通过，全局 15 项通过、0 失败。

## 验收对照

表内相对路径以 `tests/` 为根。用 `python -B -m tests.offline -q tests/路径` 复跑，`mcp/` 下服务节点另加 `--mcp`。`check_` 冷节点必须逐个启动；独立双进程入口按上文运行。

| 编号 | 可复跑节点 | 本次核对内容 |
| --- | --- | --- |
| A01 | `cli/test_mcp_entry.py`、`lifecycle/check_mcp_entry.py`、`packaging/check_wheel.py`（安装组） | 入口分流、版本和依赖标记、缺依赖不启动、帮助与默认安装隔离 |
| A02 | `cli/test_mcp_token.py`、`mcp/transport/test_security.py`、`mcp/clients/test_onboarding.py` | 终端和重定向、管理独占 14、首次接入、重置前后新旧值和 HTTP 拒绝 |
| A03 | `lifecycle/test_service_credentials.py`、`lifecycle/test_config_privacy.py`、`accounts/test_service_roundtrip.py` | 私有性检查、失败及取消、保存交错、复开、历史编码与清除范围 |
| A04 | `mcp/lifecycle/test_service.py`、`mcp/transport/test_security.py`、`mcp/lifecycle/test_shutdown.py`、`mcp/lifecycle/test_planning_shutdown.py`、`tests.offline_mcp_pair` | 单引擎、授权矩阵、启动回滚、半包、停服等规划检查、传输、保存、发布收尾后才释放独占 |
| A05 | `lifecycle/test_access_policy.py`、`gateway/test_restricted_sites.py`、`mcp/queries/test_details.py` | 站点与书链授信、旧偏好不授权、实际请求次数和拒绝路径 |
| A06 | `download_execution/test_restricted_requests.py`、`mcp/downloads/test_downloads.py`、`mcp/clients/test_multi_client.py` | 默认与自定义匿名 CDN、逐跳来源检查、凭证不跨源、拒绝诊断且不绕行或倒退用量 |
| A07 | `lifecycle/test_access_policy.py`、`scheduling/test_restricted_paths.py`、`transfer/test_restricted_root.py`、`transfer/test_restricted_io.py` | 目录优先级、路径置换、根外哨兵、分片、续传、发布与清理 |
| A08 | `mcp/clients/test_multi_client.py`、`mcp/transport/test_protocol.py`、`mcp/transport/test_safety.py` | 八项发现、两代请求、非法 JSON、业务与协议错误分层、敏感标记和响应投影 |
| A09 | `mcp/queries/test_identity.py`、`mcp/queries/test_catalog.py`、`mcp/queries/test_refresh_concurrency.py`、`mcp/downloads/test_preview.py` | 每次认证、额度未知与零、等价刷新共享、异条件隔离、迟到结果和失效 |
| A10 | `mcp/queries/test_catalog.py`、`mcp/queries/test_details.py` | 搜索与详情分离、三类原序首尾、无目录、缺失与 44/53 区分、无本地任务查询 |
| A11 | `mcp/downloads/test_downloads.py`、`mcp/downloads/test_preview.py` | 四种映射、估算和全选检查、预览不入队、服务零回调且 CLI 不变 |
| A12 | `mcp/downloads/test_submit.py`、`mcp/downloads/test_submission_edges.py`、`mcp/lifecycle/test_disconnect.py` | 重新规划、即时回执、活动重复、空选、容量和冲突整批拒绝、接收前后断连 |
| A13 | `mcp/batches/test_progress.py`、`mcp/batches/test_cancel.py`、`mcp/batches/test_retention.py`、`mcp/clients/test_multi_client.py` | 跨连接快照、卷任务归属、失败首因、停止中与终态、淘汰和重启 49 |
| A14 | `cli/test_entry.py`、`integration/test_application.py`、`integration/check_headless.py`、`mcp/clients/test_example.py` | 普通 CLI、无终端调用、旧入口拒绝、结构化示例与全新安装 |
| A15 | `contracts/test_models.py`、`kmoe/test_detail_metadata.py`、`mcp/downloads/test_downloads.py` | 旧构造与不可变模型、静态纯文本、损坏片段不阻断列卷、两跳计数和命名去重 |
| A16 | `mcp/queries/test_details.py`、`mcp/downloads/test_downloads.py`、`mcp/clients/test_example.py` | 从书链到分页、连载起始索引、同名卷按 ID 选择、失败不冒充空页 |

## 个人使用默认值调整后的离线回归

Windows、Python 3.11.9 服务组全量 1904 通过、50 跳过，MCP 双进程独占验证通过。3.9.19 的权限、令牌和受限文件请求定向组 91 通过、1 跳过。Windows 原生描述符测试区分管理员所有、额外具名只读、公共读取及写入；本机警告不包含配置内容。回环服务使用模拟取源与文件响应，不加授权参数即可匿名下载，非默认端口和伪域名仍拒绝。离线组未访问用户配置或真实站点。

## 专项授权的真实站点演练（默认值调整前）

Windows、Python 3.11.9、官方 MCP SDK 2.4.1。原配置未通过服务私有性检查；未改原配置或其权限。使用仅当前用户可访问的临时用户目录，带入已保存的当前登录，通过原生 Windows 权限检查。单进程内启动真实回环 HTTP 服务和 SDK 客户端，使用真实站点、文件服务器和文件系统，不使用模拟响应、凭证池、VIP 或回调。

- 发现 8 项工具，在线账号有效。按既有下载样本的书链 `51044` 查到 191 个番外。首次按书名搜索报 51，缩短关键词后返回 21 条，首页未命中目标；后续使用原书链，不将搜索命中计为通过。
- `search_volumes` 选出番外索引 202（标称 0.3 MB），按返回的卷 ID 预览并提交。默认授权下，额外文件来源在请求前被拒绝，终态失败 51，收到 0 字节。
- 经单独确认，仅本次启动用 `--allow-file-origin` 授权该精确 HTTPS 来源。重新提交同一卷，断开后重连查询，批次从 `queued` 经 `running` 到 `succeeded`。卷任务完成字节数与唯一 EPUB 文件大小一致（361990 字节），ZIP CRC、EPUB 类型、容器及 OPF 条目检查通过。再次预览识别已有文件，未再次提交。
- 两次提交各自前后查询的可用额度差均为 0 MB，不推断站点结算或重复扣费规则。服务正常关闭，临时配置上的 CLI 可重新进入，原配置修改时间未变。临时登录、令牌和测试文件已清理。

## 专项授权的真实站点复测（默认值调整后）

- 使用当前工作树源码。Windows 原配置通过原生只读权限检查，返回额外读取授权警告。为避免写入原配置，在私有临时目录中使用已保存的当前登录启动回环服务。发现 8 项工具，账号在线有效。
- 未指定 `--allow-file-origin`，手动文件授权数为 0。按原书链 `51044` 选中同一番外索引 202，预览 0.3 MB，仅提交一次。重连后查询到批次由 `running` 转为 `succeeded`，实际文件来源匹配内置 CDN。任务与落盘字节数均为 361990，ZIP CRC、EPUB 类型、容器及 OPF 条目检查通过。再次预览跳过已有文件。
- 完整书名搜索收到站点 HTTP 403（业务码 51）；前三个字符返回 21 条，首页没有目标。通过的是书链到文件的下载流程，不是搜索命中。
- 提交前后查询到的可用额度差为 0 MB。停服后 CLI 可重新进入，原配置文件标识、大小和修改时间未变，临时登录、令牌和下载文件已清理。

## 搜索空格编码修复后复测

- 离线回环用例通过实际请求路径复现旧版 `%20` 与站点 `+` 的差异，修复后同时验证字面加号编码为 `%2B`。Python 3.11 协议、网关和 MCP 查询定向组 420 通过，3.9 页面测试 88 通过。
- 联网使用官方 SDK 调用当前工作树的 `search_books`。完整书名 `Love Live! 番外201-400` 首页返回 HTTP 200、4 本，命中 `51044`；`Love Live!` 与 `a` 第三页均为 HTTP 200，各 21 本，共 20 页。请求均携带同站验证后更新的凭证。
- 从搜索结果打开详情首次收到 HTTP 520，第二轮复测成功，书号与书名一致。本次仅查询，未提交下载。

## 未覆盖与证据边界

- CI 已配置三平台 3.9/3.13 默认六组及 Linux、Windows 3.11/3.14 服务四组。未触发远程 CI；以上数字仅为本机结果，不推断 Linux、macOS、Python 3.13/3.14 或异登录会话通过。Windows 沙箱不支持部分较新解释器创建的私有临时目录，本地较新服务产物实际使用 3.12.3。
- POSIX 原生目录句柄、符号链接与管道、macOS 卷大小写和 Unicode 规则仍需对应环境复验。Windows 原配置只读检查通过，令牌写入和服务运行在临时配置上验证。
- 未重跑旧提交的历史对照，未验证外网反代或真实回调命令。在线演练只覆盖单卷 Refer、单流 EPUB，不替代整组旧版在线测试，也未实测线上取消、多账号或其他 CDN。历史记录不计入本次通过数。
