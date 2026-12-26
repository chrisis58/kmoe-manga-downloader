# MCP 离线测试

在仓库根目录运行。先准备依赖，再开始离线验证；不用个人配置、真实凭证、真实站点或真实下载。

## 按能力扩展与验证

前端按职责分为 `local`（命令和令牌管理）、`http`（监听、准入和生命周期）、`protocol`（工具契约与 SDK 分发）、`tools`（业务）。包初始化不导入 SDK，普通命令不依赖服务组件。

- 在 `tools/queries`、`tools/downloads` 或 `tools/batches` 中增加同类工具时，在所属包定义输入和输出模型、实现异步处理器，再在该包的 `definitions.py` 声明一个 [ToolSpec](../../src/kmdr/frontend/mcp/protocol/contracts.py)。发现与调用共用这份声明，无需在 HTTP 或 SDK 分发层另加分支。只有跨组复用的业务逻辑才放入 `tools/shared`。
- 新增工具组时，在[显式装配入口](../../src/kmdr/frontend/mcp/tools/registry.py)加入该组。服务不扫描目录，也不接受客户端注册。更新预期的公开工具清单和文档；[扩展隔离测试](transport/test_protocol.py)演示如何仅向测试实例注入工具。
- 业务测试按 `queries`、`downloads`、`batches` 分组；协议和安全测 `transport`，停服和断连测 `lifecycle`，实际客户端往返测 `clients`。例如 `python -B -m tests.offline --mcp -q tests/mcp/queries tests/mcp/transport`。冷进程和双进程仍用下方固定入口。

## 当前源码与冷启动

[CI](../../.github/workflows/unit-test.yml) 在 Linux、Windows、macOS 的 Python 3.9 和 3.13 上验证默认安装，另在 Linux 和 Windows 的 Python 3.11、3.14 上验证 `mcp` extra。使用两套互相独立的环境，分别安装 `pytest` 和当前项目（默认 `python -m pip install pytest -e .`；extra `python -m pip install pytest -e ".[mcp]"`）。以下命令逐行启动新解释器，不能在同一 pytest 进程中合并冷节点。

```sh
# 默认安装（Python 3.9–3.14）无需 SDK。
python -B -m tests.offline --collect-only -q tests
python -B -m tests.offline -q tests/lifecycle/check_mcp_entry.py
python -B -m tests.offline -q -rs tests

# 另在装有 mcp extra 和 pytest 的 Python 3.11–3.14 环境运行。
python -B -m tests.offline --mcp --collect-only -q tests
python -B -m tests.offline -q tests/lifecycle/check_mcp_entry.py
python -B -m tests.offline --mcp -q tests/mcp/check_cold_service.py
python -B -m tests.offline --mcp -q -rs tests
```

默认只收集本目录的 `test_isolation.py`。`--mcp` 会在收集前检查可选依赖是否存在，不提前导入 SDK 或应用。缺依赖、最终未选中服务节点（包括被 `-k` 等筛掉）、执行时服务节点全部跳过均非零退出。只有单独点名 `test_sdk.py` 才能独立检查 SDK 回环往返；整组验证中它与隔离自测均不能代替应用服务用例。

`check_mcp_entry.py` 两组均不加 `--mcp`，验证普通命令和帮助不导入 SDK，服务依赖不可用时不读写配置、不打开端口。`check_cold_service.py` 仅在 extra 组运行，验证真实服务可独立启动而不导入终端或 Rich。两组还须按 CI 中的冷启动循环分别验证协议、旧镜像、公开导入、无终端调用等节点。仅排查 SDK 往返时可运行 `python -B -m tests.offline --mcp -q tests/mcp/test_sdk.py`。

离线入口在 pytest 收集前切换临时用户目录和下载目录、清除代理与应用环境变量并禁止外部进程。模拟站点使用内存替身或绑定 `127.0.0.1` / `::1` 的临时端口，客户端不要继承系统代理。外部连接、名称解析、数据包和通配地址监听由离线入口拦截；不要用在线请求检查拦截是否生效。

## 独立双进程验证（仅 Windows 和 Linux）

```sh
# 两组均运行：先检查设施，再验证真实引擎的正常释放和异常退出。
python -B -m tests.offline_pair_probe
python -B -m tests.offline_pair
# 仅 extra：在运行和等待停服清理时用另一进程调用 CLI，再验证正常释放与服务重启。
python -B -m tests.offline_mcp_pair
```

用固定的零参数入口，不要直接运行 `check_pair.py`，也不要把双进程命令放入禁止派生进程的 pytest 沙箱。设施自测不代表已取得锁竞争证据；macOS 不运行以上三条命令。

## 安装产物

按[离线安装说明](../packaging/README.md)为每个平台和解释器分别准备仓库外的本地依赖目录 `CACHE`，并替换下列占位路径。准备阶段可访问包索引；复验阶段仅使用本地 wheel，在仓库外的全新环境安装本次构建的发行包，不复用可编辑安装。

```sh
# 默认组
python -m pip wheel --wheel-dir CACHE . pytest poetry-core "poetry-dynamic-versioning>=1,<2"
python -B -m tests.packaging.verify CACHE
# extra 组
python -m pip wheel --wheel-dir CACHE ".[mcp]" pytest poetry-core "poetry-dynamic-versioning>=1,<2"
python -B -m tests.packaging.verify CACHE --mcp
```

extra 产物复验包括独立服务冷启动、接入演练和客户端示例的回环往返，不能用源码测试或只收集用例替代。
